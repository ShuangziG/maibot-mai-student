# -*- coding: utf-8 -*-
"""主动发言的分时习惯：从对方真实发来的消息估计「什么时候更容易聊起来」。

只保存本地日期和小时的消息条数，不保存消息正文。先验来插件自己的课表
（上课/晚自习低，课间/放学/周末自由时间高），再以少量伪计数平滑用户样本。
最终给的是每分钟一次尝试的概率，不直接发送；硬门槛与是否真的发出仍由
share.gate 和宿主回复决定。关闭 voice.adaptive_rhythm 时不学习也不抽样。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from math import expm1
from typing import Any, Callable, Dict, List

try:
    from ..core import clock as clock_mod
    from ..core import intent as intent_mod
except ImportError:  # pragma: no cover - 单测以插件目录为根
    from core import clock as clock_mod
    from core import intent as intent_mod

STORE_KEY = "activity_rhythm"
KEEP_DAYS = 28
#: 相当于多少条均匀混入先验的消息；样本少时不会因为一两条深夜消息带偏。
PRIOR_STRENGTH = 10.0
#: 作息类型 -> 该时段里相对愿意看手机的程度。睡眠为 0；其余保留小正数。
PRIOR_WEIGHTS = {
    "sleep": 0.0,
    "exam": 0.02,
    "class": 0.06,
    "study": 0.09,
    "rest": 0.16,
    "meal": 0.32,
    "break": 0.55,
    "free": 0.90,
}


@dataclass(frozen=True)
class RhythmPlan:
    """某一分钟的概率快照；数值只解释调度，不是对用户行为的预测。"""

    hourly: List[float]
    remaining: int
    tail_mass: float
    hour_rate: float
    per_minute: float


def _hours(value: Any) -> List[int]:
    out = [0] * 24
    if isinstance(value, (list, tuple)):
        for hour in range(min(24, len(value))):
            try:
                out[hour] = max(0, int(value[hour]))
            except (TypeError, ValueError, OverflowError):
                pass
    return out


def _rows(state: Any, *, create: bool = False) -> Dict[str, Any]:
    evolution = getattr(state, "evolution", None)
    if not isinstance(evolution, dict):
        return {}
    store = evolution.get(STORE_KEY)
    if not isinstance(store, dict):
        if not create:
            return {}
        store = {}
        evolution[STORE_KEY] = store
    rows = store.get("days")
    if not isinstance(rows, dict):
        if not create:
            return {}
        rows = {}
        store["days"] = rows
    return rows


def record_user_message(state: Any, when: datetime) -> Dict[str, Any]:
    """计入一条目标用户的真实私聊消息，按本地日期、小时归档并只留 28 天。"""
    rows = _rows(state, create=True)
    key = when.date().isoformat()
    row = rows.get(key) if isinstance(rows.get(key), dict) else {}
    hours = _hours(row.get("hours"))
    hours[int(when.hour) % 24] += 1
    updated = {"hours": hours, "count": sum(hours)}
    rows[key] = updated

    valid: List[str] = []
    for day_key in sorted(rows):
        try:
            date.fromisoformat(day_key)
        except (TypeError, ValueError):
            continue
        valid.append(day_key)
    for old in valid[:-KEEP_DAYS]:
        del rows[old]
    return updated


def prior_distribution(when: datetime, difficulty: str = "normal") -> List[float]:
    """按内置课表算先验：同一种星期类型的先验完全由制度与时段决定。"""
    try:
        slots = clock_mod.slots_for(str(difficulty or "normal"), when.weekday())
    except (TypeError, ValueError):
        slots = clock_mod.slots_for("normal", when.weekday())
    weights = [0.0] * 24
    for slot in slots:
        start = max(0, min(1440, int(getattr(slot, "start_min", 0) or 0)))
        end = max(start, min(1440, int(getattr(slot, "end_min", 0) or 0)))
        kind_weight = float(PRIOR_WEIGHTS.get(str(getattr(slot, "kind", "")), 0.1))
        for hour in range(start // 60, min(24, (max(start, end - 1) // 60) + 1)):
            lo = max(start, hour * 60)
            hi = min(end, (hour + 1) * 60)
            if hi > lo:
                weights[hour] += ((hi - lo) / 60.0) * kind_weight
    total = sum(weights)
    if total <= 0.0:  # 损坏的自定义课表也退回均匀分布，避免除零
        return [1.0 / 24.0] * 24
    return [weight / total for weight in weights]


def observed_counts(state: Any, when: datetime) -> List[int]:
    """同星期类型（工作日/周末）最近 28 天的 24 个小时计数。"""
    out = [0] * 24
    today = when.date()
    weekend = today.weekday() >= 5
    for key, row in _rows(state).items():
        if not isinstance(row, dict):
            continue
        try:
            day = date.fromisoformat(str(key))
        except (TypeError, ValueError):
            continue
        age = (today - day).days
        if not 0 <= age < KEEP_DAYS or (day.weekday() >= 5) != weekend:
            continue
        for hour, count in enumerate(_hours(row.get("hours"))):
            out[hour] += count
    return out


def hourly_weights(state: Any, when: datetime) -> List[float]:
    """先验 + 用户样本的后验分布，24 项之和为 1。"""
    difficulty = str(getattr(getattr(state, "meta", None), "difficulty", "normal") or "normal")
    prior = prior_distribution(when, difficulty)
    counts = observed_counts(state, when)
    total = float(sum(counts))
    denom = PRIOR_STRENGTH + total
    result = [(PRIOR_STRENGTH * prior[h] + counts[h]) / denom for h in range(24)]
    if sum(result) <= 0.0:
        return [1.0 / 24.0] * 24
    return result


def plan(state: Any, cfg: Any, now: datetime) -> RhythmPlan:
    """把剩余额度按今天尚未过去的活跃度分配；当前小时越活跃，尝试率越高。

    每小时目标速率 = 剩余额度 * 当前小时权重 / 从现在到日终的权重之和。
    再摊到分钟内并用指数式转成概率，保证 q 在 [0, 1)，小概率时数值稳定。
    这里只算概率，不扣额度、不抛异常；配置错或网络问题由调用方兜底。
    """
    hourly = hourly_weights(state, now)
    try:
        limit = max(0, int(getattr(cfg, "daily_limit", 6) or 0))
    except (TypeError, ValueError, OverflowError):
        limit = 0
    try:
        said = int(intent_mod.said_today(state, now.date()))
    except (TypeError, ValueError, OverflowError):
        said = 0
    remaining = max(0, limit - said)
    hour = max(0, min(23, int(now.hour)))
    tail = float(sum(hourly[hour:]))
    if remaining <= 0 or tail <= 0.0 or hourly[hour] <= 0.0:
        return RhythmPlan(hourly, remaining, tail, 0.0, 0.0)
    hour_rate = max(0.0, remaining * hourly[hour] / tail)
    per_minute = -expm1(-hour_rate / 60.0)
    return RhythmPlan(hourly, remaining, tail, hour_rate, max(0.0, min(1.0, per_minute)))


def probability(state: Any, cfg: Any, now: datetime) -> float:
    """在当前节拍尝试一次的概率；默认 60 秒，非默认节拍按时间长度换算。"""
    return probability_for_interval(state, cfg, now, 60.0)


def probability_for_interval(state: Any, cfg: Any, now: datetime,
                             interval_seconds: float) -> float:
    current = plan(state, cfg, now)
    try:
        interval = float(interval_seconds)
    except (TypeError, ValueError, OverflowError):
        interval = 60.0
    if not 0.0 < interval <= 86400.0:
        interval = 60.0
    chance = -expm1(-current.hour_rate * interval / 3600.0)
    return max(0.0, min(1.0, chance))


def should_attempt(state: Any, cfg: Any, now: datetime,
                   rng: Callable[[], float]) -> bool:
    """抽一次随机门槛；rng 是返回 [0,1) 的可调用对象（便于确定性测试）。"""
    chance = probability(state, cfg, now)
    return bool(chance > 0.0 and float(rng()) < chance)


__all__ = [
    "STORE_KEY", "KEEP_DAYS", "PRIOR_STRENGTH", "PRIOR_WEIGHTS", "RhythmPlan",
    "record_user_message", "prior_distribution", "observed_counts",
    "hourly_weights", "plan", "probability", "probability_for_interval",
    "should_attempt",
]
