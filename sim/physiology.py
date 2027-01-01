# -*- coding: utf-8 -*-
"""sim/physiology.py —— 生理桥：本地影子生理模型 + 麦麦身体读写 + 无身体降级

职责（架构文档 3.2 与五点五节 sim/physiology.py 的签名合同）：

- `settle()`：本地影子模型。按 slot 类型推进 needs
  （sleep_debt / fatigue / hunger / stress / mood / health / focus / money），
  产出带 meta 的 LifeEvent（吃饭事件必须带 `food_quality` / `taste`）。
- `read_body()` / `apply_body()` / `plan_writeback()`：与「麦麦身体」的双向桥。
  bridge 是外部注入的鸭子类型对象（`.available` + `.read()` / `.write(list)`），
  **本模块不 import 任何宿主 SDK**：没有 bridge、bridge 抛异常、读数形状不对，
  三个函数都必须安全降级而不是把主循环带崩。

三条设计约束：
1. 软夹紧：每个 slot 既做增量消耗，又向「目标值」按比例松弛（relax），
   任何量都不会无限累加。30 天连续推进仍落在合理区间（tests/test_sim.py 有断言）。
2. 食物质量是**独立随机量**（区间均匀抽样），不由 hunger/money 推导；
   钱只影响吃什么（泡面 vs 盖饭），不影响这一顿好不好吃——这是刻意的：
   「今天饭堂抽风」和「我饿不饿」是两件事。
3. Slot 一律按鸭子类型使用，只读 `.id / .name / .kind / .index` 四个属性；
   时长由「名字关键词 → 画像」的本地表给出，**不依赖 clock.Slot 的 start/end**
   （clock.py 由别人实现，本模块不能 import 它）。
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple

# 包内加载优先；单测/冒烟把插件目录放进 sys.path 时退回绝对导入
try:
    from ..core.models import LifeEvent, WorldState
    from ..core.rng import chance, choice, jitter, seed_int
    from . import meals as meals_mod
    from . import meal_dialogue as dialogue_mod
except ImportError:  # pragma: no cover - 单测/冒烟以插件目录为根
    from core.models import LifeEvent, WorldState
    from core.rng import chance, choice, jitter, seed_int
    from sim import meals as meals_mod
    from sim import meal_dialogue as dialogue_mod


# ---------------------------------------------------------------- 常量

#: 参与夹紧的连续量（money 单独处理，单位是元）
FIELDS: Tuple[str, ...] = (
    "sleep_debt", "fatigue", "hunger", "stress", "mood", "health", "focus",
)

#: 身体读数覆盖本地值时保留的本地惯性比例（不瞬间跳变）
BODY_INERTIA = 0.20

#: 身体插件给的 sleep_debt 单位是「小时」，换算成 0..1 的满量程
SLEEP_DEBT_FULL_HOURS = 12.0

#: 每个难度档的夜间睡眠需求（小时）
# 生理需求的睡眠时长（小时）。这是「本该睡多少」，不是「实际睡多少」——
# 高中生实际能睡到 7.5~8h，需求却在 8.6~9.2h，差额才是睡债的来源。
# 若需求 <= 实际，睡债每天必归零，睡眠质量这条主线就废了。
NEED_HOURS = {"easy": 8.0, "normal": 8.7, "hard": 9.3}

#: 疲劳地板。休息再多也留一点底噪——否则周末十几个小时「自由」会把疲劳线性减到 0，
#: 周一从零开始，整条「周一最累」的节律就没了。
FATIGUE_FLOOR = 0.055


class SlotLike(Protocol):
    """clock.Slot 的鸭子类型：只保证这四个属性存在。"""

    id: str
    name: str
    kind: str
    index: int


# ---------------------------------------------------------------- 小工具

def _clamp01(v: float) -> float:
    """夹到 [0,1]；NaN / 非数值一律回 0（数值层不允许把 NaN 带进存档）。"""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return 0.0
    if v != v:
        return 0.0
    if v < 0.0:
        return 0.0
    if v > 1.0:
        return 1.0
    return v


def _clamp(v: float, lo: float, hi: float) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return lo
    if v != v:
        return lo
    return max(lo, min(hi, v))


def _num(v: Any) -> Optional[float]:
    """能转成有限浮点就返回，否则 None（外部读数一律走这个过闸）。"""
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def _relax(cur: float, target: float, rate: float) -> float:
    """向目标值按比例松弛：软夹紧，且避免数值瞬间跳变。"""
    return _clamp01(cur + (target - cur) * rate)


def _day_no(state: WorldState) -> int:
    """当前是第几个教学日（用于菜单轮换这类「按天确定」的随机）。"""
    career = getattr(state, "career", None)
    try:
        return max(1, int(getattr(career, "day_no", 1) or 1))
    except (TypeError, ValueError):
        return 1


def _at_str(state: WorldState) -> str:
    """事件时间戳：优先用存档里最后推进的时刻（保证回放一致），否则用当前时间。"""
    meta = getattr(state, "meta", None)
    stamp = str(getattr(meta, "last_tick", "") or "")
    if stamp and "T" in stamp:
        return stamp
    return datetime.now().replace(microsecond=0).isoformat()


def _slot_id(slot: Any) -> str:
    return str(getattr(slot, "id", "") or getattr(slot, "name", "") or "")


def _event(state: WorldState, slot_id: str, kind: str, text: str,
           valence: float = 0.0, tags: Optional[Sequence[str]] = None,
           meta: Optional[Dict[str, Any]] = None, weight: float = 1.0,
           subject: Optional[str] = None,
           actors: Optional[Sequence[str]] = None) -> LifeEvent:
    """统一的事件出口：保证 at/slot 一定有值，valence 一定夹在 -1..1。"""
    return LifeEvent(
        at=_at_str(state),
        slot=slot_id,
        kind=kind,
        subject=subject,
        actors=list(actors or []),
        valence=_clamp(valence, -1.0, 1.0),
        text=text,
        tags=list(tags or []),
        meta=dict(meta or {}),
        weight=float(weight),
    )


# ---------------------------------------------------------------- 时段画像

@dataclass(frozen=True)
class _Profile:
    """一段时段的生理净效应。增量按 45 分钟为基准线性缩放。"""

    key: str
    minutes: float
    fatigue: float = 0.0
    focus: float = 0.0
    hunger: float = 0.0
    stress: float = 0.0
    mood: float = 0.0


_PROFILES: Dict[str, _Profile] = {
    "wake": _Profile("wake", 20, fatigue=-0.020, focus=+0.020, hunger=+0.020, mood=+0.006),
    # 到校·出操：刚进校门的十几分钟，只够缓一口气，不算大课间
    "arrive": _Profile("arrive", 15, fatigue=-0.015, focus=+0.030, hunger=+0.015, mood=+0.008),
    "class": _Profile("class", 45, fatigue=+0.028, focus=-0.035, hunger=+0.035, stress=+0.010),
    "break": _Profile("break", 10, fatigue=-0.012, focus=+0.040, hunger=+0.012, stress=-0.010),
    "break_big": _Profile("break_big", 30, fatigue=-0.045, focus=+0.100, hunger=+0.025,
                          stress=-0.030, mood=+0.012),
    "study": _Profile("study", 60, fatigue=+0.022, focus=-0.030, hunger=+0.028, stress=+0.012),
    # 吃饭的 hunger 变化在 _meal 里单独算（要配合食物质量与钱），这里不再重复
    "meal": _Profile("meal", 40, fatigue=-0.015, focus=+0.020, stress=-0.020),
    "rest": _Profile("rest", 50, fatigue=-0.100, focus=+0.090, hunger=+0.015, stress=-0.030),
    "free": _Profile("free", 40, fatigue=-0.010, focus=+0.020, hunger=+0.020,
                     stress=-0.022, mood=+0.020),
    "sleep": _Profile("sleep", 440),
}

#: 名字关键词 → 画像。顺序有讲究：先长词后短词（"大课间" 必须先于 "课间"）
_NAME_RULES: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("睡眠", "睡觉", "熄灯"), "sleep"),
    (("到校", "晨检"), "arrive"),
    (("大课间", "出操", "活动课"), "break_big"),
    (("午休", "午睡"), "rest"),
    (("午餐", "午饭", "晚饭", "晚餐", "早饭", "早餐"), "meal"),
    (("洗漱", "起床", "回宿舍", "宿舍", "卧谈", "睡前"), "free"),
    (("自习", "晚读", "早读"), "study"),
    (("课间", "预备"), "break"),
    (("课", "节"), "class"),
)

_KIND_FALLBACK = {
    "class": "class", "break": "break", "meal": "meal", "rest": "rest",
    "study": "study", "sleep": "sleep", "free": "free",
}

#: 跨零点的睡眠被 clock 切成两段（sleep + sleep_late）：只让长的那段做整夜结算，
#: 短的那段做「入睡」，否则一夜会被算成两夜（睡债/疲劳双重重置）。
_SLEEP_TAIL_MARKS = ("late", "tail", "onset")


def _slot_minutes(slot: Any, default: float) -> float:
    """时段时长（分钟）。

    优先用 slot 自己报的 `minutes`（真实 clock.Slot 有这个 property），
    探不到就退回画像里的名义时长——FakeSlot 只有四个属性也照常工作，
    所以这不是硬依赖，只是「有就更准」。
    """
    m = getattr(slot, "minutes", None)
    if isinstance(m, bool):
        m = None
    if isinstance(m, (int, float)) and m > 0:
        return float(m)
    return float(default)


def _is_sleep_tail(slot: Any) -> bool:
    """是不是「跨零点后半段」那截短睡眠。"""
    sid = str(getattr(slot, "id", "") or "").lower()
    return any(mark in sid for mark in _SLEEP_TAIL_MARKS)


def _profile_of(slot: Any) -> _Profile:
    """名字优先、kind 兜底。时钟模块改名字也不会把画像搞崩。"""
    name = str(getattr(slot, "name", "") or "")
    kind = str(getattr(slot, "kind", "") or "")
    for words, key in _NAME_RULES:
        for w in words:
            if w and w in name:
                return _PROFILES[key]
    return _PROFILES[_KIND_FALLBACK.get(kind, "free")]


# ---------------------------------------------------------------- 主推进

def settle(state: WorldState, slot: SlotLike, r: Any,
           at_home: bool = False) -> List[LifeEvent]:
    """推进一个时段。返回该时段产出的 0~2 条事件（状态一定被改过）。

    at_home：她此刻在不在学校之外（周末整天在家、走读生放学后、假期）。
    生病这类「要不要去哪里」的文案按它分场合，别让在家的人冒出「去医务室」。
    """
    prof = _profile_of(slot)
    events: List[LifeEvent] = []

    if prof.key == "sleep":
        if _is_sleep_tail(slot):
            _sleep_onset(state)
        else:
            events.extend(_night_sleep(state, slot, prof, r))
            events.extend(_sickness(state, slot, r, at_home=at_home))
        return events

    if prof.key == "meal":
        events.extend(_meal(state, slot, r, at_home=at_home))
    else:
        _apply_profile(state, prof, slot)
        if prof.key == "class":
            events.extend(_doze(state, slot, prof, r))

    _mean_revert(state)
    events.extend(_sickness(state, slot, r, at_home=at_home))
    return events


def _apply_profile(state: WorldState, prof: _Profile, slot: Any = None) -> None:
    """增量消耗：睡债越高，同样的课上得更累、恢复得更差。"""
    n = state.needs
    k = max(0.2, _slot_minutes(slot, prof.minutes) / 45.0)
    debt = _clamp01(n.sleep_debt)

    # 疲劳：消耗是线性的，恢复是**边际递减**的。
    # 越不累，同样一段休息带来的恢复越少；再叠一个地板，周末就不会被一路压到 0。
    fatigue_delta = prof.fatigue * k * (1.0 + 0.35 * debt)
    if fatigue_delta < 0.0:
        fatigue_delta *= 0.25 + 0.75 * n.fatigue
        n.fatigue = _clamp01(max(FATIGUE_FLOOR, n.fatigue + fatigue_delta))
    else:
        n.fatigue = _clamp01(n.fatigue + fatigue_delta)

    # 专注：恢复同样边际递减（快到 0.75 时再休息也涨不动）
    focus_delta = prof.focus * k * (1.0 - 0.30 * debt)
    if focus_delta > 0.0:
        focus_delta *= max(0.15, 1.15 - n.focus)
    n.focus = _clamp01(n.focus + focus_delta)

    n.hunger = _clamp01(n.hunger + prof.hunger * k)

    # 压力：缓解也递减，别让一个周末把压力抹成 0
    stress_delta = prof.stress * k
    if stress_delta < 0.0:
        stress_delta *= 0.30 + 0.70 * n.stress
    n.stress = _clamp01(n.stress + stress_delta)

    # 情绪：正向加成递减，避免连续 12 小时自由把心情钉在 1.0 附近
    if prof.mood > 0.0:
        n.mood = _clamp01(n.mood + prof.mood * k * max(0.10, 1.10 - n.mood))
    else:
        n.mood = _clamp01(n.mood + prof.mood * k)
    if prof.key in ("class", "study"):
        # 清醒时间本身也在累积睡债（很小，主要靠夜间结算）
        n.sleep_debt = _clamp01(n.sleep_debt + 0.0015 * k)


def _mean_revert(state: WorldState) -> None:
    """所有慢变量向「由当前状态推出的目标值」松弛：这是不发散的根。"""
    n = state.needs
    unwell = _clamp01(0.55 * n.sleep_debt + 0.45 * n.fatigue)

    target_mood = _clamp01(0.58 + 0.10 * n.health - 0.20 * unwell
                           - 0.12 * n.stress - 0.08 * n.hunger)
    n.mood = _relax(n.mood, target_mood, 0.12)

    target_focus = _clamp01(0.72 - 0.45 * n.fatigue - 0.30 * n.sleep_debt
                            - 0.12 * n.stress + 0.10 * (n.mood - 0.5))
    n.focus = _relax(n.focus, target_focus, 0.18)

    target_health = _clamp01(0.95 - 0.30 * n.sleep_debt
                             - 0.20 * _clamp01(n.hunger - 0.5) - 0.10 * n.stress)
    n.health = _relax(n.health, target_health, 0.06)

    target_stress = _clamp01(0.22 + 0.30 * _clamp01(n.sleep_debt - 0.25)
                             + 0.25 * n.fatigue)
    n.stress = _relax(n.stress, target_stress, 0.10)

    n.fatigue = _clamp01(n.fatigue)
    n.money = max(0.0, float(n.money))


def _doze(state: WorldState, slot: Any, prof: _Profile, r: Any) -> List[LifeEvent]:
    """上课走神（身体层，不是违纪层：被老师抓住由 rules.check_slot 判）。"""
    n = state.needs
    if n.fatigue <= 0.72:
        return []
    p = _clamp01(0.25 * (n.fatigue - 0.72) / 0.28)
    if not chance(r, p):
        return []
    return [_event(state, _slot_id(slot), "身体", "课上眼皮一直在打架，黑板上的字开始飘",
                   -0.12, ["身体", "犯困"], {"doze": True}, 0.6)]


# ---------------------------------------------------------------- 夜间睡眠

def _sleep_onset(state: WorldState) -> None:
    """跨零点后半段（23:00-24:00）的睡眠：刚躺下，只给一点恢复，不做整夜结算。"""
    n = state.needs
    n.fatigue = _clamp01(max(FATIGUE_FLOOR, n.fatigue - 0.060 * (0.25 + 0.75 * n.fatigue)))
    n.focus = _clamp01(n.focus + 0.020 * max(0.15, 1.15 - n.focus))
    n.hunger = _clamp01(n.hunger + 0.020)
    n.sleep_debt = _clamp01(n.sleep_debt - 0.010)
    n.mood = _clamp01(n.mood + 0.010)


def _night_sleep(state: WorldState, slot: Any, prof: _Profile, r: Any) -> List[LifeEvent]:
    """夜间结算：睡债、疲劳、专注一起重置。熬夜在这里发生并加剧睡债。"""
    n = state.needs
    diff = str(getattr(getattr(state, "meta", None), "difficulty", "normal") or "normal")
    need = NEED_HOURS.get(diff, 7.5)

    hours = _slot_minutes(slot, prof.minutes) / 60.0 + jitter(r, -0.35, 0.30)
    owl_p = _clamp01(0.10 + 0.45 * _clamp01(n.sleep_debt - 0.15)
                     + 0.20 * _clamp01(0.5 - n.mood))
    night_owl = chance(r, owl_p)
    if night_owl:
        hours -= jitter(r, 0.6, 1.9)
    hours = max(3.0, hours)

    target_debt = _clamp01((need - hours) / 5.0)
    n.sleep_debt = _relax(n.sleep_debt, target_debt, 0.65)
    n.fatigue = _relax(n.fatigue, _clamp01(0.10 + 0.55 * n.sleep_debt), 0.80)
    n.focus = _relax(n.focus, _clamp01(0.62 - 0.30 * n.sleep_debt), 0.85)
    n.stress = _relax(n.stress, _clamp01(0.18 + 0.30 * n.sleep_debt), 0.55)
    n.health = _relax(n.health, _clamp01(0.94 - 0.25 * n.sleep_debt), 0.15)
    n.hunger = _clamp01(n.hunger + 0.10)
    n.mood = _clamp01(n.mood + 0.02 * (1.0 - 2.0 * _clamp01(n.sleep_debt)))

    hours = round(hours, 1)
    meta: Dict[str, Any] = {
        "sleep_hours": hours, "need_hours": need,
        # 这是结算后的只读读数，不是待叠加的增量。字段名不能叫 sleep_debt，
        # 否则引擎会把已经生效的睡债再当 delta 乘一遍（睡一觉反而更欠债）。
        "night_owl": night_owl, "sleep_debt_after": round(n.sleep_debt, 3),
        "writeback": True,
    }
    sid = _slot_id(slot) or "sleep"
    if night_owl:
        return [_event(state, sid, "身体", "又熬到很晚才睡，只睡了 %.1f 小时" % hours,
                       -0.35, ["身体", "熬夜"], meta, 1.2)]
    if hours < need - 1.2:
        return [_event(state, sid, "身体", "没睡够，只睡了 %.1f 小时" % hours,
                       -0.20, ["身体", "睡眠不足"], meta, 1.0)]
    if hours > need + 0.8:
        return [_event(state, sid, "身体", "难得睡够了 %.1f 小时" % hours,
                       +0.25, ["身体", "睡够"], meta, 0.9)]
    return []


# ---------------------------------------------------------------- 吃饭

_MENU: Dict[str, Tuple[str, ...]] = {
    "午餐": ("番茄炒蛋盖饭", "红烧肉饭", "土豆炖牛肉", "青椒肉丝", "鸡腿饭", "香菇滑鸡",
             "麻辣烫", "蛋炒饭", "酸菜鱼", "咖喱鸡", "排骨面", "手抓饼"),
    "晚餐": ("西红柿鸡蛋面", "肉末茄子", "炒河粉", "水饺", "麻辣香锅", "红烧鸡块",
             "青椒土豆丝", "蛋包饭", "酸辣粉", "砂锅粥", "卤肉饭", "牛肉面"),
    "其他": ("包子豆浆", "煎饼果子", "牛奶面包", "粥和小菜", "炒面", "关东煮"),
}
_CHEAP: Tuple[str, ...] = ("泡面", "馒头咸菜")
#: 没钱时的兜底菜：前两个哪都成立，第三个按场合换——
#: 在校能蹭「食堂剩的菜」，在家只能热剩饭。「食堂」不许出现在在家的句子里。
_CHEAP_SCHOOL: Tuple[str, ...] = _CHEAP + ("食堂剩的菜",)
_CHEAP_HOME: Tuple[str, ...] = _CHEAP + ("剩饭热了热",)
_COST = {"午餐": 14.0, "晚餐": 13.0, "其他": 7.0}


def _meal(state: WorldState, slot: Any, r: Any,
          at_home: bool = False) -> List[LifeEvent]:
    """吃饭：按学段、预算和所在场所选一餐；质量独立于贫富，只有实测缺陷才难吃。

    选餐在 sim.meals.plan_meal 里完成；本函数负责扣款、补需求、落成事件及饭后用药。
    """
    n = state.needs
    # 只有这一顿收到过对方的明确推荐或超时自选记录了日程计划菜才会带 preferred；用过即清。
    # preference.source == "user" 才算用户推荐；self_timeout 只作本人决定偏好传入 plan_meal，
    # 实际吃了什么由 note_settled_meal 回写到 last.actual_dish。
    preferred = dialogue_mod.preferred_for(state, slot)
    is_user_rec = bool(preferred) and dialogue_mod.preferred_source_for(state, slot) == "user"
    plan = meals_mod.plan_meal(state, slot, r, at_home=bool(at_home), preferred=preferred)
    dialogue_mod.consume_preference(state, slot)
    followed = bool(is_user_rec and plan["venue"] == "校外小店" and plan["name"] == preferred)
    rec_meta = (preferred or None) if is_user_rec else None
    menu, cost, quality = str(plan["name"]), float(plan["price"]), float(plan["quality"])
    taste, poor, meal = str(plan["taste"]), bool(plan["poor"]), str(plan["meal"])
    venue, text, defect = str(plan["venue"]), str(plan["text"]), plan.get("defect")
    n.money = round(max(0.0, float(n.money) - cost), 2)
    # 吃饱和程度用乘法；紧手时食堂份量更小，但不改变这一餐本身的质量抽样。
    n.hunger = _clamp01(n.hunger * 0.18 + jitter(r, -0.03, 0.06) + (0.08 if poor else 0.0))
    n.mood = _clamp01(n.mood + (quality - 0.50) * 0.12)
    n.health = _clamp01(n.health + (quality - 0.48) * 0.05)
    n.stress = _clamp01(n.stress - 0.015)
    valence = _clamp((quality - 0.50) * 0.9, -0.6, 0.6)
    canteen = {"when": str(getattr(slot, "name", "") or ""), "quality": round(quality, 2),
               "taste": taste, "dish": menu, "venue": venue, "price": cost,
               "defect": defect, "reason": plan.get("reason"), "poor": poor,
               "recommendation": rec_meta, "followed_recommendation": followed}
    meta = {
        "food_quality": round(quality, 2), "taste": taste, "menu": menu,
        "cost": cost, "money_left": n.money, "meal": meal, "poor": poor,
        "writeback": True, "venue": venue, "defect": defect, "canteen": canteen,
        "recommendation": rec_meta, "followed_recommendation": followed,
        "cny_feast": bool(plan.get("cny_feast")),
    }
    if plan.get("cny_feast"):
        meta["photo_scene"] = "holiday"
    meal_tags = ["身体", "吃饭", taste, venue] + (["年夜饭"] if plan.get("cny_feast") else [])
    events = [_event(state, _slot_id(slot), "身体", text, valence,
                     meal_tags, meta, 1.2 if plan.get("cny_feast") else 1.0)]
    dialogue_mod.note_settled_meal(state, slot, menu)

    # —— 例行吃药：只执行外部医嘱（麦麦身体经 set_medication 下达）——
    # 挂在三餐上。吃什么药、吃多久都照 plan 来，疗效不在这里算；
    # 每吃一剂就回报一次（log_medication），由身体自己记账。
    med = state.evolution.get("medication") if isinstance(state.evolution, dict) else None
    if isinstance(med, dict) and med.get("drug"):
        drug = str(med["drug"])
        sid = _slot_id(slot) or "meal"
        if _med_expired(med, state):
            state.evolution.pop("medication", None)
            events.append(_event(state, sid + ":med", "身体",
                                 "到日子了，按医嘱把%s停了" % drug,
                                 0.10, ["身体", "停药"],
                                 {"medication_end": drug, "writeback": True}, 0.7))
        else:
            med["times"] = int(med.get("times", 0)) + 1
            events.append(_event(state, sid + ":med", "身体",
                                 choice(r, _DOSE_TEXTS) % drug,
                                 -0.05, ["身体", "吃药"],
                                 {"medication": drug, "dose": True,
                                  "writeback": True}, 0.5))
    return events


def _med_expired(med: Dict[str, Any], state: WorldState) -> bool:
    """医嘱的 until 到期没有（含当天）。没写 until 或拿不到今天就不算到期。"""
    until = str(med.get("until") or "").strip()
    if not until:
        return False
    today = str(getattr(state.meta, "last_tick", "") or "")[:10]
    if not today:
        return False
    return today > until


#: 饭后跟药的句式（%s = 药名）
_DOSE_TEXTS: Tuple[str, ...] = ("饭后把%s吃了", "拿水把%s吞了", "就着水把%s吃了")


# ---------------------------------------------------------------- 生病

#: 生病文案按件拼装：症状、场所、动作分开存，场所词只从变量进句子。
#: 好处是「走读生周末冒出医务室」这类串台从结构上不可能发生——
#: 换场合只换 _SICK_PLACE / _SICK_ACTIONS，句子框架不用动。
#: 症状与动作再按轻重分两档：轻＝自己解决，重＝找大人/上医院。
_SICK_SYMPTOMS = {
    "light": ("有点低烧", "低烧了", "有点发烧"),
    "heavy": ("烧得厉害", "发起了高烧"),
}
_SICK_PLACE = {"school": "医务室", "home": "医院"}
_SICK_ACTIONS = {
    ("school", "light"): ("课间去{place}拿了药", "去{place}量了体温，拿了药"),
    ("school", "heavy"): ("被班主任送去{place}，给家里打了电话",
                          "被同学扶着去了{place}，班主任联系了家里"),
    ("home", "light"): ("自己找了药吃", "翻了退烧药出来，就水吃了"),
    ("home", "heavy"): ("去{place}挂了个号，拿了药回来", "被家里带着去{place}看了，拿了药回来"),
}
_SICK_COST = {("school", "light"): 15.0, ("school", "heavy"): 25.0,
              ("home", "light"): 12.0, ("home", "heavy"): 45.0}
#: 饭后跟药的句式（%s = 药名）。吃什么药、吃多久由外部（麦麦身体）通过
#: set_medication 指挥，这里只照排；没有医嘱就不吃药。
_DOSE_TEXTS: Tuple[str, ...] = ("饭后把%s吃了", "拿水把%s吞了", "就着水把%s吃了")


def _sickness(state: WorldState, slot: Any, r: Any,
              at_home: bool = False) -> List[LifeEvent]:
    """健康掉到 0.5 以下才有概率倒下；概率随健康继续下滑而升高。

    两条趋势判定：
    - 严不严重按概率走：健康越接近底线，越倾向按重病处理（概率随 severity 升）。
      低烧大概率自己解决——在家翻药自己吃，在校课间去趟医务室；
      重了才会去医院/被班主任送去医务室。
    - 场合分池：走读生周末不存在「医务室」，在家没有班主任。

    这件事不管「之后怎么治」：开药、疗程、剂量是外部指挥的事（身体插件
    通过 set_medication 下医嘱，学生侧照排并回报 log_medication）。
    """
    n = state.needs
    if n.health > 0.50:
        return []
    p = _clamp01((0.50 - n.health) * 0.35)
    if not chance(r, p):
        return []
    n.health = _clamp01(n.health - 0.06)
    n.fatigue = _clamp01(n.fatigue + 0.10)
    n.mood = _clamp01(n.mood - 0.08)

    severity = _clamp01((0.50 - n.health) / 0.50)
    scene = "home" if at_home else "school"
    grade = "heavy" if chance(r, _clamp01(severity * 1.2 - 0.10)) else "light"
    text = "%s，%s" % (choice(r, _SICK_SYMPTOMS[grade]),
                       choice(r, _SICK_ACTIONS[(scene, grade)]).format(place=_SICK_PLACE[scene]))
    cost = _SICK_COST[(scene, grade)]
    n.money = max(0.0, round(float(n.money) - cost, 2))
    meta = {"sick": True, "cost": cost, "severity": round(severity, 2), "writeback": True}

    # 向身体申请开药：病人只报症状，开不开、开什么由身体决定（它经
    # set_medication 回传医嘱，学生侧照排）。防刷屏——没有在执行的医嘱时，
    # 一天最多申请一次；身体不开，明天病还没好会带着新的严重度再申请。
    evo = state.evolution if isinstance(state.evolution, dict) else {}
    active = evo.get("medication")
    today = str(getattr(state.meta, "last_tick", "") or "")[:10]
    asked = evo.get("med_request")
    if not (isinstance(active, dict) and active.get("drug")) \
            and not (isinstance(asked, dict) and asked.get("day") == today and today):
        if isinstance(evo, dict):
            evo["med_request"] = {"day": today}
        meta["request_medication"] = {"severity": round(severity, 2), "scene": scene}
    return [_event(state, _slot_id(slot) or "sick", "身体", text,
                   -0.4 if grade == "light" else -0.6, ["身体", "生病"],
                   meta, 1.3)]


# ---------------------------------------------------------------- 身体桥（读）

def _bridge_ready(bridge: Any) -> bool:
    """bridge 是否可用：存在、available 为真、有可调用的 read。"""
    if bridge is None:
        return False
    available = getattr(bridge, "available", True)
    if callable(available):
        try:
            available = available()
        except Exception:
            return False
    if not available:
        return False
    return callable(getattr(bridge, "read", None))


def _readings_from_raw(raw: Any) -> Optional[Dict[str, float]]:
    """把读回来的原始对象过闸：必须是「非空且没报错」的 dict。"""
    if not isinstance(raw, dict) or not raw:
        return None
    if raw.get("ok") is False:
        return None
    return _normalize_readings(raw)


def _discard_awaitable(obj: Any) -> None:
    """同步上下文里摸到协程只能关掉，否则会留一条 never awaited 的警告。"""
    closer = getattr(obj, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:
            pass


def read_body(bridge: Any) -> Optional[Dict[str, float]]:
    """读麦麦身体（同步路径）。任何一步不对都返回 None（= 用本地影子模型）。

    降级条件：没传 bridge / available 为假 / 没有 read / read 抛异常 /
    返回不是非空 dict / 返回 ok=False。
    注意：若 bridge 的 read() 是协程（例如 interfaces/body_bridge.py 的异步实现），
    同步函数等不了它，这里会安全降级 —— 走 async 的 `aread_body()`。
    """
    if not _bridge_ready(bridge):
        return None
    try:
        raw = bridge.read()
    except Exception:
        # 身体插件超时 / 未就绪 / 字段改名：都不能拖垮主循环
        return None
    if inspect.isawaitable(raw):
        _discard_awaitable(raw)
        return None
    return _readings_from_raw(raw)


async def aread_body(bridge: Any) -> Optional[Dict[str, float]]:
    """读麦麦身体（异步路径）。

    接线用这个：真实 bridge 的 read() 是协程，同步 read_body() 只能降级。
    """
    if not _bridge_ready(bridge):
        return None
    try:
        raw = bridge.read()
        if inspect.isawaitable(raw):
            raw = await raw
    except Exception:
        return None
    return _readings_from_raw(raw)


async def awrite_back(bridge: Any, actions: Optional[List[Dict[str, Any]]]) -> Any:
    """把 plan_writeback() 的产物交给身体（异步路径）。失败一律吞掉。"""
    if bridge is None or not actions:
        return []
    writer = getattr(bridge, "write", None)
    if not callable(writer):
        return []
    try:
        result = writer(list(actions))
        if inspect.isawaitable(result):
            result = await result
        return result if result is not None else []
    except Exception:
        return []


def _unit(v: Any) -> Optional[float]:
    """0..1 或 0..100 自适应：> 1.5 认为是百分数。"""
    f = _num(v)
    if f is None:
        return None
    return _clamp01(f / 100.0) if f > 1.5 else _clamp01(f)


def _debt_unit(v: Any) -> Optional[float]:
    """sleep_debt：身体给的是小时（如 3.2），<= 1 视为已归一。"""
    f = _num(v)
    if f is None:
        return None
    if f > 1.0:
        return _clamp01(f / SLEEP_DEBT_FULL_HOURS)
    return _clamp01(f)


def _normalize_readings(raw: Dict[str, Any]) -> Dict[str, float]:
    """把身体的各种可能形状压成 needs 口径。认不出的字段直接忽略。"""
    src: Dict[str, Any] = raw
    nested = raw.get("state")
    if isinstance(nested, dict) and nested:
        merged = dict(raw)
        merged.update(nested)
        src = merged
    sleep = raw.get("sleep") if isinstance(raw.get("sleep"), dict) else {}

    out: Dict[str, float] = {}

    def put(key: str, value: Any) -> None:
        unit = _unit(value)
        if unit is not None:
            out[key] = round(unit, 4)

    debt = _debt_unit(src.get("sleep_debt", sleep.get("debt_h")))
    if debt is not None:
        out["sleep_debt"] = round(debt, 4)

    # 疲劳：身体用 energy（0..100，越高越有劲）表达，也可直接给 fatigue
    if _num(src.get("fatigue")) is not None:
        put("fatigue", src.get("fatigue"))
    else:
        energy = _unit(src.get("energy"))
        if energy is not None:
            out["fatigue"] = round(1.0 - energy, 4)

    put("hunger", src.get("hunger"))
    put("stress", src.get("stress"))
    put("health", src.get("health"))

    # 情绪：mood_tone(-60..40) 是慢底色，mood_valence(-100..100) 是当场情绪
    tone = _num(src.get("mood_tone"))
    if tone is not None:
        out["mood"] = round(_clamp01((tone + 60.0) / 100.0), 4)
    else:
        put("mood", src.get("mood"))
        if "mood" not in out and _num(src.get("mood_valence")) is not None:
            out["mood"] = round(_clamp01(0.5 + float(src["mood_valence"]) / 200.0), 4)

    # 专注：身体没有这个量，从疲劳与睡债推一个（标记来源是派生值）
    if "fatigue" in out and "sleep_debt" in out:
        out["focus"] = round(_clamp01(0.62 - 0.50 * out["fatigue"]
                                      - 0.35 * out["sleep_debt"]), 4)

    glucose = _num(src.get("glucose"))
    if glucose is not None:
        out["glucose"] = round(glucose, 3)   # 仅供上层表达，不参与 needs
    return out


def apply_body(state: WorldState, readings: Optional[Dict[str, Any]]) -> None:
    """用身体读数覆盖 needs，但保留本地值的 20% 惯性（不瞬间跳变）。"""
    if not isinstance(readings, dict) or not readings:
        return
    needs = getattr(state, "needs", None)
    if needs is None:
        return
    for key in FIELDS:
        if key not in readings:
            continue
        body = _num(readings.get(key))
        if body is None:
            continue
        local = _num(getattr(needs, key, 0.0)) or 0.0
        blended = _clamp01(local * BODY_INERTIA + _clamp01(body) * (1.0 - BODY_INERTIA))
        setattr(needs, key, blended)


# ---------------------------------------------------------------- 身体桥（写）

#: 纯生理成因的课堂异常：痛经、低血糖，身体侧 pain / 血糖通路已经压情绪和抬压力，
#: 跳过情绪写回以免叠加。
_PHYSIO_ANOMALIES = frozenset({"period_cramp", "low_blood_sugar"})

#: 触发情绪写回的最小 |valence|：过滤 ±0.15 以内的日常流水账，少发空 RPC、少占名额
_MOOD_MIN_VALENCE = 0.15

#: 底色增量换算与限幅：mood_tone 是 -60~+40、τ=4h 的慢变量，小步慢推
_TONE_GAIN = 26.0
_TONE_SINGLE_MIN, _TONE_SINGLE_MAX = -16.0, 12.0
#: 单轮结算的正/负向底色增量额度各自封顶，保证净偏移落在 [-26, +18] 内不叠爆
_TONE_ROUND_POS_CAP = 18.0
_TONE_ROUND_NEG_CAP = 26.0

#: 单次写回上限：一次结算不该给身体塞一屏指令（非情绪写回优先，情绪补足剩余名额）
WRITEBACK_CAP = 12


def _request_id(ev: LifeEvent) -> str:
    """幂等键：同一事件重复 planning 得到同一 id，身体那边只生效一次。"""
    base = "%s|%s|%s|%s" % (
        getattr(ev, "at", ""), getattr(ev, "slot", ""),
        getattr(ev, "kind", ""), str(getattr(ev, "text", ""))[:24],
    )
    return "w%012d" % (seed_int(base) % 10 ** 12)


def plan_writeback(state: WorldState, events: Optional[List[LifeEvent]]) -> List[Dict[str, Any]]:
    """把事件翻译成身体插件的写操作（log_meal / adjust_mood 等）。

    产出是纯 JSON 原生类型，调用方直接 `bridge.write(list)`。
    带 `from_body` 标记的事件不回写，避免「读进来又写回去」的回声。
    吃饭、开药申请、吃药、运动排在情绪条目之前，保证不被情绪写回挤掉名额。
    """
    out: List[Dict[str, Any]] = []
    mood_ops: List[Dict[str, Any]] = []
    tone_pos_sum = 0.0
    tone_neg_sum = 0.0
    seen: set = set()
    for ev in events or []:
        if not isinstance(ev, LifeEvent):
            continue
        meta = dict(ev.meta or {})
        if meta.get("from_body"):
            continue
        rid = _request_id(ev)
        if rid in seen:
            continue
        seen.add(rid)

        menu = meta.get("menu")
        if menu:
            out.append({
                # op 是自描述字段；kind 是 body_bridge.write() 实际分派用的字段
                "op": "log_meal",
                "kind": "meal",
                "meal_kind": "meal",
                "items": [str(menu)],
                "portion": 1.0,
                "note": str(ev.text or "")[:80],
                "request_id": rid + ":meal",
            })

        # 生病申请开药：学生侧只报症状与严重度，医嘱由身体决定后经
        # set_medication 回传。身体没实现这个接口时只是拿到失败回执。
        ask = meta.get("request_medication")
        if isinstance(ask, dict):
            out.append({
                "op": "request_medication",
                "kind": "request_medication",
                "severity": ask.get("severity"),
                "scene": str(ask.get("scene") or ""),
                "note": str(ev.text or "")[:80],
                "request_id": rid + ":ask",
            })

        # 吃药：像吃饭一样把药物递给身体（log_medication）。医嘱由外部经
        # set_medication 下达，这里只报「她真的按时吃了什么药」；药物对
        # 疾病的影响由身体自己算，我们不做任何疗效建模。
        med = meta.get("medication")
        if med:
            out.append({
                "op": "log_medication",
                "kind": "medication",
                "items": [str(med)],
                "note": str(ev.text or "")[:80],
                "request_id": rid + ":med",
            })

        # 大课间跑操与体育课：让身体真的动起来（log_exercise 只认「什么运动」，
        # 不收强度——日程给不出配速，硬塞一个 high 只是假装知道）。
        slot_id = str(getattr(ev, "slot", "") or "")
        subject = str(getattr(ev, "subject", "") or "")
        exercise: Optional[tuple] = None
        if slot_id == "break_big":
            exercise = ("跑操：绕操场长跑 + 广播体操", 20)
        elif subject == "体育" or slot_id.startswith("pe"):
            exercise = (str(ev.text or "体育课")[:40] or "体育课", 40)
        if exercise is not None:
            out.append({
                "op": "log_exercise",
                "kind": "exercise",
                "exercise": exercise[0],
                "minutes": int(exercise[1]),
                "source": "maibot-mai-student",
                "request_id": rid + ":exercise",
            })

        valence = _clamp(getattr(ev, "valence", 0.0) or 0.0, -1.0, 1.0)
        anomaly = str(meta.get("anomaly") or "")
        is_physio = ev.kind == "身体" or anomaly in _PHYSIO_ANOMALIES
        if not is_physio and abs(valence) >= _MOOD_MIN_VALENCE:
            tone = _clamp(valence * _TONE_GAIN, _TONE_SINGLE_MIN, _TONE_SINGLE_MAX)
            if tone > 0.0:
                room = max(0.0, _TONE_ROUND_POS_CAP - tone_pos_sum)
                tone = min(tone, room)
                tone_pos_sum += tone
            elif tone < 0.0:
                room = max(0.0, _TONE_ROUND_NEG_CAP - tone_neg_sum)
                tone = -min(-tone, room)
                tone_neg_sum += -tone
            label = str(meta.get("interaction") or meta.get("trigger")
                        or meta.get("meal") or ev.kind)
            mood_ops.append({
                "op": "adjust_mood",
                "kind": "mood",
                # 底色增量交给身体 apply_emotion(tone_delta=...)（身体 1.5.5+ 生效；
                # 旧版身体 **kwargs 吞掉不报错，仍按下方 valence/stress_delta 生效）
                "tone_delta": round(tone, 1),
                # 一时情绪与短脉冲压力收小：大头已由 tone_delta 走 4h 底色与欣快/烦躁
                "stress_delta": int(max(-6, min(6, round(-valence * 10.0)))),
                "valence": round(max(-18.0, min(18.0, valence * 30.0)), 1),
                "reason": label,          # body_bridge 用 reason
                "label": label,           # 审计用
                "request_id": rid + ":mood",
            })

    head = out[:WRITEBACK_CAP]
    room_left = max(0, WRITEBACK_CAP - len(head))
    return head + mood_ops[:room_left]


__all__ = [
    "FIELDS", "BODY_INERTIA", "SLEEP_DEBT_FULL_HOURS", "NEED_HOURS",
    "SlotLike", "settle", "read_body", "aread_body", "apply_body",
    "plan_writeback", "awrite_back",
]
