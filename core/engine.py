# -*- coding: utf-8 -*-
"""主引擎：幂等推进 catch_up、日结、考试结算、WebUI 快照。

一条硬约定：**所有随机都从 core.rng.rng_for(seed, 日期, 时段 id, 盐) 取**，
所以「离线补算」与「当初实时算」结果一致，同一个世界可以完整重放。

离线追平三档（设计文档第二节）：
- 缺失 <= 12 小时：逐格结算（该发的消息不发，状态与记忆照常入账）；
- 缺失 >  12 小时：按「夜间休眠」处理，只结算睡眠与日级（考试/排名不受影响）；
- 缺失 >  7 天 ：整体压缩成一条「这段时间过去了」的回忆，不逐格补算。

与其它模块的边界：
- 事件内容由 core/events.py 生成；本文件只负责「什么时候结算、结算谁」；
- 生理数值的精细模型属于 sim/physiology.py。本文件带一份**最小兜底结算**
  （SLOT_EFFECTS + _DAY_PULL），保证没有生理桥时 needs 也不会爆；
  生理桥在的时候通过 Hooks.on_slot 叠加更真实的漂移（会叠两次，见报告）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from . import calendar as calendar_mod
from . import clock
from . import events as event_gen
from . import rhythm as rhythm_mod
from . import timetable
from .models import (
    USER_NPC_ID,
    LifeEvent,
    MemoryEntry,
    WorldState,
    pronoun_of,
)
from .rng import jitter, rng_for

#: 离线追平阈值（小时）：超过就抽算主睡眠、三餐和代表性活动，不逐格重放
CATCHUP_MAX_HOURS = 12.0

#: 离线压缩阈值（天）：超过就压成一条回忆
COMPRESS_DAYS = 7

#: 事件数值效果的统一缩放。一天结算二十来个时段、十几个事件，
#: 单条 effect 若按原值累加会把慢变量推到底，所以这里统一打折后落地。
EVENT_EFFECT_SCALE = 0.4

#: 每天最多沉淀几条回忆（防止一次性刷屏）
MEMORY_PER_DAY = 4

#: 事件值不值得变成回忆：有分量（weight 高）或者情绪够重
MEMORY_WEIGHT = 1.2
MEMORY_VALENCE = 0.45

#: 时段兜底结算：kind -> {字段: 每分钟变化率}。这是「本地影子生理」的最小版。
#: 调参原则：**让一天的漂移合计接近 0**。这样日内有起伏（上午越上越累、午饭回血、
#: 大课间松一口气），日间却不会单向漂到 0 或 1——真正推动状态的是事件与制度压力。
SLOT_EFFECTS: Dict[str, Dict[str, float]] = {
    clock.KIND_CLASS: {"fatigue": 0.0017, "focus": -0.00050, "hunger": 0.0010,
                       "stress": 0.00015, "mood": -0.00017},
    clock.KIND_STUDY: {"fatigue": 0.0015, "focus": -0.00070, "hunger": 0.0007,
                       "stress": 0.00030, "mood": -0.00020},
    clock.KIND_BREAK: {"fatigue": -0.0012, "focus": 0.00080, "mood": 0.00022, "stress": -0.00040},
    clock.KIND_MEAL: {"hunger": -0.0090, "mood": 0.00022, "fatigue": -0.0005, "focus": 0.0002},
    clock.KIND_REST: {"fatigue": -0.0010, "focus": 0.00120, "hunger": 0.0004},
    clock.KIND_SLEEP: {"sleep_debt": -0.00020, "fatigue": -0.0008, "hunger": 0.0005},
    clock.KIND_FREE: {"mood": 0.00012, "fatigue": -0.0007, "stress": -0.00022},
}

#: 线性软夹紧（v <- v * k + c）：均衡点 = c / (1 - k)
#: 只用于「有明确物理含义、可以无限累加后衰减」的量。
#: 情绪与专注不用这套——它们从慢变量推导（见 _targets），否则一天的十几条
#: 事件会把它们单向推到 0 或 1。
_DAY_PULL: Dict[str, Tuple[float, float]] = {
    "stress": (0.70, 0.105),
    "fatigue": (0.70, 0.090),
    "health": (0.88, 0.105),
    "hunger": (0.55, 0.130),
}

#: 情绪/专注每天向「推导目标」靠拢的比例（0.55 = 一天能纠正一半多）
TARGET_PULL = 0.55

#: 生活费：每 N 天到账一次，金额（元）
ALLOWANCE_EVERY_DAYS = 30
ALLOWANCE_AMOUNT = 1800.0

_NEED_FIELDS = ("sleep_debt", "fatigue", "hunger", "stress", "mood", "health", "focus")
_VITAE_FIELDS = ("ability", "interest", "emotion")


# ---------------------------------------------------------------- 小工具

def _naive(value: Optional[datetime]) -> datetime:
    """统一成本地 naive datetime（存档里的时间串没有时区）。"""
    if value is None:
        return datetime.now().replace(microsecond=0)
    if value.tzinfo is not None:
        return value.astimezone().replace(tzinfo=None, microsecond=0)
    return value.replace(microsecond=0)


def _iso(value: datetime) -> str:
    return _naive(value).isoformat()


def _parse_iso(text: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00").split("+")[0])
    except (ValueError, TypeError):
        return None


def _clamp01(value: float) -> float:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return 0.0
    if value != value:
        return 0.0
    return max(0.0, min(1.0, value))


# ---------------------------------------------------------------- 结果与钩子

@dataclass
class TickResult:
    """一次推进的结果。events 是要发出去/写回去的，memories 是沉淀下来的。"""

    events: List[LifeEvent] = field(default_factory=list)
    memories: List[MemoryEntry] = field(default_factory=list)
    slots_done: int = 0
    skipped_slots: int = 0
    notes: List[str] = field(default_factory=list)
    compressed: bool = False   # 是否走了「超过 7 天压缩」分支

    def to_dict(self) -> dict:
        return {
            "events": [e.to_dict() for e in self.events],
            "memories": [m.to_dict() for m in self.memories],
            "slots_done": int(self.slots_done),
            "skipped_slots": int(self.skipped_slots),
            "notes": list(self.notes),
            "compressed": bool(self.compressed),
        }


class Hooks:
    """E2/E3 注入的副作用集合：全部可选、全部默认 no-op。

    引擎对钩子只有两个要求：不许抛异常（抛了会被吞掉并记一条 note）、
    不许改签名。想加更真实的生理/关系/表达，就覆盖下面四个方法。
    """

    #: 是否装了「麦麦身体」（WebUI 的体征地显示「在线」还是「本地影子模型」）
    body_online: bool = False

    def on_slot(self, state: WorldState, slot: clock.Slot, events: List[LifeEvent], r,
                day: Optional[date] = None) -> List[LifeEvent]:
        """每个时段结算完调用；可以改 state，也可以追加事件。"""
        return []

    def on_day(self, state: WorldState, day: date, r) -> List[LifeEvent]:
        """日结时调用（月考/排名/约谈之类挂在这里）。"""
        return []

    def on_writeback(self, state: WorldState, events: List[LifeEvent]) -> None:
        """把熬夜/饭堂/体育课写回麦麦身体。"""
        return None

    def polish(self, events: List[LifeEvent], state: WorldState) -> List[LifeEvent]:
        """LLM 润色（可异步，由调用方 await）。默认原样返回。"""
        return list(events)


class _CfgView:
    """把 WorldMeta 包装成 calendar 能吃的配置对象（Engine 没有 cfg 参数）。"""

    def __init__(self, state: WorldState, cfg: Any = None):
        self._state = state
        self._cfg = cfg

    @property
    def difficulty(self) -> str:
        raw = _cfg_branch(self._cfg, "world", "difficulty", None) if self._cfg is not None else None
        if raw:
            return clock.normalize_difficulty(raw)
        return clock.normalize_difficulty(getattr(self._state.meta, "difficulty", "normal"))


# ---------------------------------------------------------------- 引擎

class Engine:
    """世界推进器。一个实例对应一份 WorldState；调用方负责存档。"""

    def __init__(self, state: WorldState, *, hooks: Optional[Hooks] = None, seed: Optional[int] = None,
                 cfg: Any = None):
        self.state = state
        self.hooks = hooks or Hooks()
        self.cfg = cfg
        self.seed = int(seed if seed is not None else (state.meta.seed or 0))
        state.meta.seed = self.seed
        state.vitae.ensure_all()
        self._cfg_view = _CfgView(state, cfg)
        self._week_cache: Dict[int, Dict[int, List[str]]] = {}
        last = _parse_iso(state.meta.last_tick)
        self._now_cache: Optional[datetime] = _naive(last) if last else None
        self._result: TickResult = TickResult()
        self._mem_counter: Dict[str, int] = {}
        self._llm_used = 0
        self._llm_day = ""
        self._immediate_meal_slots: List[tuple] = []
        self._deferred_meal: Optional[Dict[str, Any]] = None

    # ------------------------------------------------------------ 只读视图

    @property
    def difficulty(self) -> str:
        return clock.normalize_difficulty(getattr(self.state.meta, "difficulty", "normal"))

    def _plan_kind(self, day: date) -> str:
        from .stages import stage_of_state
        if stage_of_state(self.state) == "senior":
            return calendar_mod.day_plan_kind(day, self.state, self._cfg_view)
        try:
            from ..sim import campus_runtime
        except ImportError:
            from sim import campus_runtime
        return campus_runtime.plan_kind_for(self.state, day, self.cfg)

    def _slots(self, day: date, plan: Optional[str] = None, bounds: Optional[Dict[str, int]] = None) -> List[clock.Slot]:
        """按学段给出 24 小时平铺表；旧高中仍走原 clock 表。"""
        from .stages import stage_of_state
        plan = plan or self._plan_kind(day)
        bounds = bounds if bounds is not None else self._bounds(day)
        try:
            from ..sim import campus_runtime
        except ImportError:  # 顶层单测 / 插件包两种导入路径
            from sim import campus_runtime
        return list(campus_runtime.slots_for(stage_of_state(self.state), self.difficulty, plan, bounds))

    def _bounds(self, day: date) -> Dict[str, int]:
        """这一天几点起、几点睡（纯查询，不写存档；写存档在 _remember）。"""
        try:
            return rhythm_mod.bounds(self.state, day, self.cfg)
        except Exception:  # noqa: BLE001 - 作息层坏了就退回静态时段表，别拖垮推进
            return {}

    def _remember(self, day: date) -> None:
        """把这一天的作息落进存档：默认值也算，之后就能被 LLM/手动改写。"""
        try:
            rhythm_mod.ensure_day(self.state, day, self.cfg)
        except Exception:  # noqa: BLE001
            pass

    def _week_no_for(self, day: date) -> int:
        day_date = day.date() if isinstance(day, datetime) else day
        start = _parse_iso(self.state.career.semester_start)
        start_date = start.date() if start else calendar_mod.semester_start_for(day_date)
        total = max(1, int(self.state.career.total_weeks or calendar_mod.SEMESTER_WEEKS))
        week = (day_date - start_date).days // 7 + 1
        return max(1, min(total, week))

    def _week(self, week_no: int) -> Dict[int, List[str]]:
        key = int(week_no)
        if key not in self._week_cache:
            self._week_cache[key] = timetable.build_week(
                self.seed, self.difficulty, key
            )
        return self._week_cache[key]

    def _subject_of(self, day: date, slot: clock.Slot) -> Optional[str]:
        from .stages import stage_of_state
        stage = stage_of_state(self.state)
        if stage != "senior":
            try:
                from ..sim import campus_runtime
            except ImportError:
                from sim import campus_runtime
            return campus_runtime.course_for(self.state, slot, stage=stage, day=day) or None
        period = slot.period
        if period is None:
            return None
        return timetable.subject_at(self._week(self._week_no_for(day)), day.weekday(), period)

    # ------------------------------------------------------------ 数值结算

    def _apply_needs(self, deltas: Dict[str, float]) -> None:
        needs = self.state.needs
        for key, delta in deltas.items():
            if key == "money":
                needs.money = max(0.0, float(needs.money) + float(delta))
            elif key in _NEED_FIELDS:
                setattr(needs, key, _clamp01(float(getattr(needs, key)) + float(delta)))

    def _apply_vitae(self, subject: Optional[str], deltas: Dict[str, float]) -> None:
        if not subject:
            return
        vitae = self.state.vitae
        for key, delta in deltas.items():
            if key == "emotion":
                current = float(vitae.emotion.get(subject, 0.0)) + float(delta)
                vitae.emotion[subject] = max(-1.0, min(1.0, current))
            else:
                current = float(vitae.__dict__[key].get(subject, 0.45)) + float(delta)
                vitae.__dict__[key][subject] = _clamp01(current)

    def _apply_baseline(self, slot: clock.Slot, minutes: int, r) -> None:
        """时段兜底结算：按分钟数线性推进，带一点确定性抖动（避免曲线太死板）。"""
        table = SLOT_EFFECTS.get(slot.kind)
        if not table or minutes <= 0:
            return
        deltas: Dict[str, float] = {}
        for key, rate in table.items():
            wobble = 1.0 + jitter(r, -0.12, 0.12)
            deltas[key] = float(rate) * minutes * wobble
        self._apply_needs(deltas)

    def _apply_event(self, ev: LifeEvent, subject: Optional[str]) -> None:
        """事件自带的效果写在 meta 里；引擎负责落地（数值软夹紧）。"""
        meta = ev.meta or {}
        needs_delta: Dict[str, float] = {}
        vitae_delta: Dict[str, float] = {}
        for key, value in meta.items():
            if key in _NEED_FIELDS or key == "money":
                try:
                    needs_delta[key] = float(value)
                except (TypeError, ValueError):
                    continue
            elif key in _VITAE_FIELDS:
                try:
                    vitae_delta[key] = float(value)
                except (TypeError, ValueError):
                    continue
        if needs_delta:
            campus = meta.get("campus") if isinstance(meta.get("campus"), dict) else {}
            is_meal = campus.get("category") == "meal"
            scaled = {k: v * EVENT_EFFECT_SCALE for k, v in needs_delta.items()}
            if is_meal and "money" in needs_delta:
                # 餐费是实际扣款，不是情绪权重：按计划价足额扣。
                scaled["money"] = needs_delta["money"]
            self._apply_needs(scaled)
        if vitae_delta:
            self._apply_vitae(subject, {k: v * EVENT_EFFECT_SCALE for k, v in vitae_delta.items()})

    # ------------------------------------------------------------ 记录

    def _push_recent(self, ev: LifeEvent) -> None:
        row = ev.to_dict()
        row["meta"] = dict(ev.meta or {})   # recent 里留一份 meta，WebUI 取饭堂质量要用
        self.state.push_recent(row)

    def _maybe_remember(self, ev: LifeEvent, day: date) -> None:
        worth = float(ev.weight) >= MEMORY_WEIGHT or abs(float(ev.valence)) >= MEMORY_VALENCE
        if not worth:
            return
        key = day.isoformat()
        used = self._mem_counter.get(key, 0)
        if used >= MEMORY_PER_DAY:
            return
        self._mem_counter[key] = used + 1
        entry = ev.to_memory(
            "%s-%s-%d" % (key, ev.slot or "x", used + 1),
            self.state.needs.to_dict(),
        )
        self.state.add_memory(entry)
        self._result.memories.append(entry)

    def _run_hook(self, name: str, func, *args) -> List[LifeEvent]:
        try:
            out = func(*args)
        except Exception as exc:  # noqa: BLE001 - 钩子绝不能拖垮主流程
            self._result.notes.append("钩子 %s 出错：%s" % (name, exc))
            return []
        if not out:
            return []
        return [x for x in out if isinstance(x, LifeEvent)]

    # ------------------------------------------------------------ 结算单元

    def queue_meal_settlement(self, day_iso: str, slot_id: str) -> bool:
        """请求在下一次 catch_up 里立刻结算被 hold 住的那一餐（不等 slot_end，也不重复结算）。"""
        key = "%s|%s" % (str(day_iso or "")[:10], str(slot_id or ""))
        if not key.split("|")[0] or not key.split("|")[1]:
            return False
        early = self.state.evolution.get("early_meal_slots") if isinstance(self.state.evolution, dict) else {}
        if isinstance(early, dict) and key in early:
            return False
        queued = ["%s|%s" % (str(d), str(s)) for d, s in self._immediate_meal_slots]
        if key not in queued:
            self._immediate_meal_slots.append((str(day_iso)[:10], str(slot_id)))
        return True

    def _is_slot_settled_early(self, day: date, slot_id: str) -> bool:
        early = self.state.evolution.get("early_meal_slots") if isinstance(self.state.evolution, dict) else {}
        return isinstance(early, dict) and ("%s|%s" % (day.isoformat(), slot_id)) in early

    def _run_immediate_meals(self, now: datetime) -> None:
        """立刻结算排队的 hold 餐；先结算再登记 early，避免 _settle_slot 开头把自己拦掉。"""
        pending_list, self._immediate_meal_slots = self._immediate_meal_slots, []
        if not pending_list:
            return
        if not isinstance(self.state.evolution, dict):
            self.state.evolution = {}
        early = self.state.evolution.setdefault("early_meal_slots", {})
        if not isinstance(early, dict):
            early = {}
            self.state.evolution["early_meal_slots"] = early
        # 只保留最近几天的记录，防存档无限膨胀。
        keep_from = (now.date() - timedelta(days=5)).isoformat()
        for k in list(early.keys()):
            if str(k)[:10] < keep_from:
                early.pop(k, None)
        for day_iso, slot_id in pending_list:
            key = "%s|%s" % (day_iso, slot_id)
            if key in early:
                continue
            try:
                d = date.fromisoformat(day_iso)
                slots = self._slots(d, self._plan_kind(d), self._bounds(d))
                slot = next((s for s in slots if str(getattr(s, "id", "")) == slot_id), None)
                if slot is None:
                    continue
                self._settle_slot(d, slot)
                early[key] = now.isoformat()
            except Exception as exc:  # noqa: BLE001 - 单格失败走正常时段结算兜底
                self._result.notes.append("提前结算 %s 失败：%s" % (key, exc))

    def _settle_slot(self, day: date, slot: clock.Slot) -> List[LifeEvent]:
        if self._is_slot_settled_early(day, str(getattr(slot, "id", "") or "")):
            return []
        self._remember(day)
        # 追平历史时 meta.last_tick 还停在被离线打断的那一刻，而 on_slot 里的事件
        # （在家生活、人际、节拍）都拿它当「现在几点」。不拨到这一格的结束时刻，
        # 补算出来的事情会全挤在同一个时间点上——离线一整天时看着像全都发生在深夜。
        end = clock.slot_end(day, slot)
        cap = getattr(self, "_now_cache", None)
        if cap is None or end <= cap:
            self.state.meta.last_tick = _iso(end)
        subject = self._subject_of(day, slot)
        r_slot = rng_for(self.seed, day, slot.id, "slot")
        r_event = rng_for(self.seed, day, slot.id, "event")
        r_hook = rng_for(self.seed, day, slot.id, "hook")

        needs_before = tuple(float(getattr(self.state.needs, f)) for f in _NEED_FIELDS)

        from .stages import stage_of_state
        _has_campus = stage_of_state(self.state) != "senior"
        # 三餐统一由 on_slot → physiology._meal → sim.meals 记账出句。
        # 旧叙事模板若再生成一份 meal_canteen，同一顿会出现两条菜、两套钱和两种口感。
        _physiology_owns_meal = slot.kind == clock.KIND_MEAL
        generated = [] if (_has_campus or _physiology_owns_meal) else event_gen.generate(
            self.state, slot, subject, r_event, now=clock.slot_end(day, slot)
        )
        # day 必须一起传：钩子要靠它去周课表里取「这一节上什么」，
        # 只靠 state.meta.last_tick 会拿到上一次推进的日期（跨天结算时全错）。
        extra = self._run_hook("on_slot", self.hooks.on_slot, self.state, slot, generated, r_hook, day)
        all_events = list(generated) + list(extra)

        # 生理兜底让位：钩子（sim/physiology.settle）已经动过 needs 就不再叠加基线漂移，
        # 否则两套模型会叠着推，睡觉也补不回来。没有钩子时这里是唯一的漂移来源。
        needs_after = tuple(float(getattr(self.state.needs, f)) for f in _NEED_FIELDS)
        if needs_before == needs_after:
            self._apply_baseline(slot, slot.minutes, r_slot)

        for ev in all_events:
            self._apply_event(ev, subject)
            self._push_recent(ev)
            self._maybe_remember(ev, day)
        self._result.events.extend(all_events)
        self._result.slots_done += 1
        return all_events

    def _sleep_night(self, day: date, r) -> None:
        """夜间休眠：一觉的粗略记账（> 12h 离线分支与日结都会用）。"""
        deltas = {
            "sleep_debt": -0.22 * (1.0 + jitter(r, -0.1, 0.1)),
            "fatigue": -0.26 * (1.0 + jitter(r, -0.1, 0.1)),
            "health": 0.012,
            "hunger": 0.06,
        }
        self._apply_needs(deltas)

    def _day_settle(self, day: date) -> None:
        """日结：睡眠记账、软夹紧、生活费、标签闭环、日历推进、关系衰减钩子。"""
        self._remember(day)
        r_day = rng_for(self.seed, day, "day", "settle")

        extra = self._run_hook("on_day", self.hooks.on_day, self.state, day, r_day)
        for ev in extra:
            self._apply_event(ev, ev.subject)
            self._push_recent(ev)
            self._maybe_remember(ev, day)
        self._result.events.extend(extra)

        # 生活费到账（按学期第几天，每 30 天一次）
        day_no = int(self.state.career.day_no or 1)
        if day_no % ALLOWANCE_EVERY_DAYS == 0:
            self._apply_needs({"money": ALLOWANCE_AMOUNT})
            self._result.notes.append("生活费到账 %.0f 元" % ALLOWANCE_AMOUNT)

        # 明天要不要早起：初高中上学日按档位记账，大学只记自然作息，不套高中
        # 的升学/名次压力。低压档的清晨也少加一点负担，放学能真的喘口气。
        from .stages import stage_of_state
        stage = stage_of_state(self.state)
        tomorrow = day + timedelta(days=1)
        pressure = 1.0 + calendar_mod.DIFFICULTY_PRESSURE.get(self.difficulty, 0.0)
        if stage == "college":
            self._apply_needs({"sleep_debt": -0.04 if self.difficulty == "easy" else -0.02,
                               "stress": -0.025 if self.difficulty == "easy" else -0.015})
        elif stage == "junior":
            if calendar_mod.is_school_day(tomorrow, self._cfg_view):
                mult = {"easy": 0.40, "normal": 0.65, "hard": 0.90}.get(self.difficulty, 0.65)
                self._apply_needs({"sleep_debt": (0.05 + 0.09 * float(self.state.needs.fatigue)) * mult,
                                   "stress": 0.035 * mult * pressure})
            else:
                self._apply_needs({"sleep_debt": -0.08, "stress": -0.06})
        elif calendar_mod.is_school_day(tomorrow, self._cfg_view):
            # 高中旧口径：睡得不够（越累越补不回来）+ 制度压力往上顶一格
            self._apply_needs({
                "sleep_debt": 0.10 + 0.15 * float(self.state.needs.fatigue),
                "stress": 0.06 * pressure,
            })
        else:
            self._apply_needs({"sleep_debt": -0.06, "stress": -0.04})

        # 软夹紧：把极端值慢慢拉回均衡
        needs = self.state.needs
        for key, (keep, const) in _DAY_PULL.items():
            setattr(needs, key, _clamp01(float(getattr(needs, key)) * keep + const))
        # 情绪与专注不是被事件堆出来的，而是被身体状态推出来的：
        # 睡债高 / 疲劳高 / 压力大 -> 专注上不去；压力大 / 睡不够 / 饿 -> 情绪差
        for key, target in self._targets().items():
            current = float(getattr(needs, key))
            setattr(needs, key, _clamp01(current * (1.0 - TARGET_PULL) + target * TARGET_PULL))

        # 人格标签闭环：事件累积 -> 长出标签 -> 反过来影响事件权重
        for tag in event_gen.update_tags(self.state):
            self._result.notes.append("解锁标签：%s" % tag)

        # 日历推进（学期切换/周次/考试提示都在 calendar 里）
        self._result.notes.extend(calendar_mod.advance_day(self.state, day))

    def _targets(self) -> Dict[str, float]:
        """由慢变量推导的情绪/专注目标值。有界是结构保证的，不靠夹紧兜底。"""
        needs = self.state.needs
        stress = float(needs.stress)
        fatigue = float(needs.fatigue)
        hunger = float(needs.hunger)
        health = float(needs.health)
        sleep_debt = float(needs.sleep_debt)
        mood = 0.62 - 0.35 * stress - 0.20 * fatigue + 0.10 * (1.0 - hunger) + 0.10 * (health - 0.5)
        focus = 0.85 - 0.45 * fatigue - 0.20 * stress - 0.25 * sleep_debt
        return {"mood": _clamp01(mood), "focus": _clamp01(focus)}

    # ------------------------------------------------------------ 三个分支

    def _last_tick(self) -> Optional[datetime]:
        return _parse_iso(self.state.meta.last_tick)

    def _all_days(self, first: date, stop: date) -> List[date]:
        out: List[date] = []
        day = first
        while day < stop and len(out) < 4000:
            out.append(day)
            day += timedelta(days=1)
        return out

    def _freeze_rhythm(self, first: date, last: date) -> None:
        """先把这一段涉及的日子作息定死，再去列时段表。

        几点睡、放学后怎么过都依赖「此刻的状态」。如果列表时现算、结算时才落账，
        中间结算完别的日子状态已经变了，两边就会对不上（列出来是晚自习、
        结算出来人在家里）。所以先落账、后列表。
        """
        for day in self._all_days(first, last + timedelta(days=1)):
            self._remember(day)

    def _slotwise(self, last: datetime, now: datetime, hold: Optional[Any] = None) -> None:
        """逐格结算已结束的时段；饭点可按 hold 暂停在开饭那一刻，等一句推荐。"""
        self._freeze_rhythm(last.date(), now.date())
        pairs = clock.elapsed_slots_between(
            self.difficulty, last, now, CATCHUP_MAX_HOURS, self._plan_kind, self._bounds, self._slots
        )
        for day, slot in pairs:
            self._settle_slot(day, slot)
        for day in self._all_days(last.date(), now.date()):
            self._day_settle(day)
        # 只拦「眼下这顿、还没结束」的饭，不追着已经吃完的旧饭问推荐。
        if hold is not None:
            today = now.date()
            try:
                slots = self._slots(today, self._plan_kind(today), self._bounds(today))
            except Exception:  # noqa: BLE001 - 拿不到作息就照常结算
                slots = []
            minute = now.hour * 60 + now.minute
            current = next((s for s in slots if int(getattr(s, "start_min", -1)) <= minute < int(getattr(s, "end_min", -1))), None)
            if current is not None and getattr(current, "kind", "") == clock.KIND_MEAL:
                try:
                    wanted = hold(today, current)
                except Exception:  # noqa: BLE001 - 提问不能拖垮记账
                    wanted = None
                if wanted:
                    start = clock.slot_start(today, current)
                    prior = self._last_tick()
                    if prior is None or prior <= start:
                        self.state.meta.last_tick = _iso(start)
                        self._deferred_meal = {"day": today.isoformat(), "slot_id": str(getattr(current, "id", "")), "info": dict(wanted) if isinstance(wanted, dict) else {}}
                        self._result.notes.append("%-8s还没吃，先停在开饭这会儿" % str(getattr(current, "name", "这一餐")))

    def _night(self, last: datetime, now: datetime) -> None:
        """> 12h：夜间休眠分支。

        不逐格补算（省时间），但**必须补算几个代表时段**：
        「一天只开一次」的用户间隔正好 24 小时，永远走这里；
        如果一格都不补，他每天打开看到的就是一个没有事件的空壳。
        取 6 个有内容的时段（上课/吃饭/课间/自习）作为这一天的切片。

        注意**今天也要补**：晚上关掉、第二天中午再打开时，上午那半天的时段
        已经结束了，不补的话她今天就是一张白纸（周末尤其明显：整天都是自由时间，
        而自由时间正是「她自己在过」的部分）。今天的时段只结算已经过去的，
        日结留给明天，避免同一天结两次。
        """
        def evenly(items, count):
            """按整天跨度均匀取样，保留一天的起承转合；不是只取前几节。"""
            if len(items) <= count:
                return list(items)
            return [items[(i * len(items)) // count] for i in range(count)]

        days = self._all_days(last.date(), now.date() + timedelta(days=1))
        for day in days:
            try:
                plan_kind = self._plan_kind(day)
                slots = self._slots(day, plan_kind, self._bounds(day))
            except Exception:  # noqa: BLE001 - 追平分支不能因为日程取不到就整段废掉
                plan_kind, slots = "", []
            # 只补「还没结算过」的时段：今天不算没结束的；last 当天不算
            # last 之前已经由正常 tick 结算过的（否则同一天的课会被补第二遍）。
            elapsed = []
            for s in slots:
                end = clock.slot_end(day, s)
                if day == now.date() and end > now:
                    continue
                if day == last.date() and end <= last:
                    continue
                elapsed.append(s)
            if not elapsed:
                self._remember(day)
                continue
            # 能量连续性：早餐、午餐、晚餐是生理锚点，每顿都结算，不能再被
            # 「只挑前六个时段」截掉；错过哪顿就由真实的肠胃消耗承担后果。
            meals = [s for s in elapsed if getattr(s, "kind", "") == clock.KIND_MEAL]
            # 一夜只还一次睡债：只认当天的主睡眠，不认午夜前那截浅睡眠尾巴。
            sleeps = [s for s in elapsed if getattr(s, "kind", "") == clock.KIND_SLEEP
                      and int(getattr(s, "start_min", 0) or 0) < 12 * 60
                      and int(getattr(s, "minutes", 0) or 0) >= 90]
            anchor_ids = {id(s) for s in meals + sleeps}
            if clock.is_home_plan(plan_kind):
                # 在家的日子：自由时间才是主体，光结算三顿饭等于又回到「只会空闲」。
                activity = [s for s in elapsed if getattr(s, "kind", "") == clock.KIND_FREE
                            and id(s) not in anchor_ids]
                others = evenly(activity, 4)
            else:
                activity = [s for s in elapsed if getattr(s, "kind", "") in ("class", "break", "study", "free", "rest")
                            and id(s) not in anchor_ids
                            and not str(getattr(s, "id", "")).startswith(("wake", "before_sleep", "wash"))]
                others = evenly(activity, 4)
            # 仍保留代表性抽样（上限不是固定 6，三顿和必要的主睡眠优先于活动）。
            picked = sorted(meals + sleeps + others, key=lambda s: int(getattr(s, "index", 0) or 0))
            seen_ids = set()
            for slot in picked:
                sid = str(getattr(slot, "id", "") or "")
                if sid in seen_ids:
                    continue
                seen_ids.add(sid)
                try:
                    self._settle_slot(day, slot)
                except Exception as exc:  # noqa: BLE001 - 一格坏了不能拖垮整天
                    self._result.notes.append("夜间补算 %s/%s 失败：%s: %s"
                                              % (day, getattr(slot, "id", "?"),
                                                 type(exc).__name__, exc))
                    continue
            if day < now.date():
                self._day_settle(day)
            self._remember(day)
        hours = (now - last).total_seconds() / 3600.0
        self._result.skipped_slots = int(max(0.0, hours) * 3)
        self._result.notes.append(
            "离线 %.1f 小时：补算了到点的主睡眠、三餐和几段代表性活动" % hours
        )

    def _compress(self, last: datetime, now: datetime) -> None:
        """> 7 天：压成一条回忆，不逐格补算（防止一次打开算半天）。"""
        days = max(1, (now.date() - last.date()).days)
        text = "这段时间过去了……%s 到 %s，一共 %d 天，好像什么都没记住。" % (
            last.strftime("%m-%d"),
            now.strftime("%m-%d"),
            days,
        )
        entry = MemoryEntry(
            id="compact-%s" % now.date().isoformat(),
            at=_iso(now),
            slot="",
            kind="回忆",
            valence=-0.05,
            text=text,
            tags=["压缩", "离线"],
            body=self.state.needs.to_dict(),
        )
        self.state.add_memory(entry)
        self._result.memories.append(entry)
        self._result.compressed = True
        self._result.skipped_slots = days * 24
        self._result.notes.append("离线 %d 天，压缩成一条回忆" % days)

        # 这么久没管，状态整体往好的方向靠一点（放了个长假的感觉）
        self._apply_needs({"sleep_debt": -0.25, "fatigue": -0.20, "stress": -0.15, "mood": 0.15})
        for day in self._all_days(last.date(), now.date()):
            calendar_mod.advance_day(self.state)

    # ------------------------------------------------------------ 对外接口

    def _sync_calendar_from_cfg(self) -> bool:
        """按 [world].sync_calendar 更新校历模块运行时旗标（默认 False 保持原规则）。"""
        enabled = bool(_cfg_branch(self.cfg, "world", "sync_calendar", False))
        calendar_mod.set_sync_calendar(enabled)
        return enabled

    def catch_up(self, now: Optional[datetime] = None, origin: str = "catch_up", hold: Optional[Any] = None) -> TickResult:
        """从 state.meta.last_tick 幂等推进到 now（合同签名）。

        幂等：连续调两次，第二次 slots_done == 0 且不产事件。
        """
        now = _naive(now)
        sync_on = self._sync_calendar_from_cfg()
        self._result = TickResult()
        self._now_cache = now
        self._deferred_meal: Optional[Dict[str, Any]] = None
        last = self._last_tick()

        if last is None:
            self._ensure_career(now.date())
            self.state.meta.last_tick = _iso(now)
            self.state.meta.origin = origin
            self._result.notes.append("首次运行：从 %s 开始计时" % _iso(now))
            return self._result

        if self._immediate_meal_slots:
            self._run_immediate_meals(now)
            last = self._last_tick()
            if last is None:
                self.state.meta.last_tick = _iso(now)
                last = now

        if now <= last:
            if sync_on:
                calendar_mod.sync_career_to_date(self.state, now.date())
            self._result.notes.append("时间未推进（last_tick=%s）" % _iso(last))
            return self._result

        gap = now - last
        if gap > timedelta(days=COMPRESS_DAYS):
            self._compress(last, now)
        elif gap > timedelta(hours=CATCHUP_MAX_HOURS):
            self._night(last, now)
        else:
            self._slotwise(last, now, hold=hold)

        if self._deferred_meal is not None:
            # 停在开饭时刻：这一段还没结算，等对方回个推荐或到点自己决定。
            if sync_on:
                calendar_mod.sync_career_to_date(self.state, now.date())
            self.state.meta.origin = origin
            if self._result.events:
                try:
                    self.hooks.on_writeback(self.state, self._result.events)
                except Exception as exc:  # noqa: BLE001
                    self._result.notes.append("钩子 on_writeback 出错：%s" % exc)
            return self._result
        if sync_on:
            calendar_mod.sync_career_to_date(self.state, now.date())
        self.state.meta.last_tick = _iso(now)
        self.state.meta.origin = origin
        if self._result.events:
            try:
                self.hooks.on_writeback(self.state, self._result.events)
            except Exception as exc:  # noqa: BLE001
                self._result.notes.append("钩子 on_writeback 出错：%s" % exc)
        return self._result

    def settlement(self, now: Optional[datetime] = None) -> TickResult:
        """只结算到当前时刻，不追平历史（WebUI 的「立即结算一次」）。"""
        now = _naive(now)
        if self._sync_calendar_from_cfg():
            calendar_mod.sync_career_to_date(self.state, now.date())
        self._result = TickResult()
        self._now_cache = now
        last = self._last_tick() or now
        current = clock.current_slot(self.difficulty, now, self._plan_kind, self._bounds)
        floor = max(last, clock.slot_start(now.date(), current))

        if floor < now:
            self._slotwise(floor, now)
        if self._result.slots_done == 0:
            self._settle_slot(now.date(), current)
            self._result.notes.append("只结算当前时段（不追平历史）")

        self.state.meta.last_tick = _iso(now)
        self.state.meta.origin = "settlement"
        return self._result

    def _ensure_career(self, today: date) -> None:
        """把 career 对齐到真实日期（首次运行/跨学期读档时用）。"""
        if self._sync_calendar_from_cfg():
            calendar_mod.sync_career_to_date(self.state, today)
            return
        career = self.state.career
        start = _parse_iso(career.semester_start)
        start_date = start.date() if start else calendar_mod.semester_start_for(today)
        career.semester_start = start_date.isoformat()
        offset = max(0, (today - start_date).days)
        if int(career.day_no or 1) <= 1:
            career.day_no = offset + 1
        total = max(1, int(career.total_weeks or calendar_mod.SEMESTER_WEEKS))
        career.week_no = max(1, min(total, offset // 7 + 1))
        career.grade = max(1, min(3, (int(career.term or 1) + 1) // 2))

    # ------------------------------------------------------------ 快照

    def mark_llm_use(self, count: int = 1) -> None:
        """给 E3/E4 记一次 LLM 调用，snapshot 的 llm.used_today 就是它。"""
        today = date.today().isoformat()
        if self._llm_day != today:
            self._llm_day = today
            self._llm_used = 0
        self._llm_used += max(0, int(count))

    def snapshot(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        """给 WebUI 的整份只读视图（键名严格对齐 docs/design/01-webui-spec.md）。"""
        now = _naive(now or self._now_cache or datetime.now())
        st = self.state
        day = now.date()
        diff = self.difficulty
        plan = self._plan_kind(day)
        bounds = self._bounds(day)
        from .stages import stage_of_state
        stage = stage_of_state(st)
        slots = self._slots(day, plan, bounds)
        current = clock.slot_at_kind(plan, diff, now.time(), **bounds) if stage == "senior" else next(
            (s for s in slots if s.start_min <= now.hour * 60 + now.minute < s.end_min), slots[-1])
        minute = now.hour * 60 + now.minute
        week_no = self._week_no_for(day)
        week = self._week(week_no)

        def subject_of_slot(d: date, slot: clock.Slot) -> Optional[str]:
            return self._subject_of(d, slot)

        timeline = []
        for slot in slots:
            done = slot.end_min <= minute
            is_current = slot.start_min <= minute < slot.end_min
            timeline.append({
                "id": slot.id,
                "name": slot.name,
                "start": slot.start,
                "end": slot.end,
                "kind": slot.kind,
                "done": bool(done),
                "current": bool(is_current),
                "subject": subject_of_slot(day, slot),
            })

        today_rows = [
            row for row in st.recent
            if str(row.get("at") or "").startswith(day.isoformat())
        ]
        meals = []
        for row in today_rows:
            canteen = (row.get("meta") or {}).get("canteen")
            if isinstance(canteen, dict):
                meals.append(dict(canteen))

        # 周六周日也进表：那两天不排课，但「在家的一天」本身也是她的作息，
        # 课表里只画周一到周五会让人以为周末不存在。
        days_count = 7
        start = _parse_iso(st.career.semester_start)
        start_date = start.date() if start else calendar_mod.semester_start_for(day)
        week_days = []
        for wd in range(days_count):
            wd_date = start_date + timedelta(days=(int(week_no) - 1) * 7 + wd)
            day_plan = self._plan_kind(wd_date)
            day_slots = self._slots(wd_date, day_plan, self._bounds(wd_date))
            if stage == "senior":
                subjects = timetable.subjects_of(week, wd)
            else:
                subjects = list(dict.fromkeys(
                    subject for subject in (self._subject_of(wd_date, s) for s in day_slots)
                    if subject))
            week_days.append({
                "weekday": wd,
                "label": timetable.WEEKDAY_LABEL[wd],
                "date": wd_date.isoformat(),
                "plan": day_plan,
                "home": bool(clock.is_home_plan(day_plan)),
                "subjects": subjects,
                "slots": [
                    {
                        "name": s.name,
                        "start": s.start,
                        "end": s.end,
                        "kind": s.kind,
                        "subject": (subjects[s.period - 1] if s.period and s.period <= len(subjects) else None) if stage == "senior" else (self._subject_of(wd_date, s) or None),
                    }
                    for s in day_slots
                ],
            })

        left = max(0, current.end_min - minute)
        span = max(1, current.minutes)
        progress = min(1.0, max(0.0, (minute - current.start_min) / span))

        return {
            "meta": {
                "difficulty": diff,
                "grade": int(st.career.grade or 1),
                "term": int(st.career.term or 1),
                "week_no": int(week_no),
                "semester_start": st.career.semester_start,
                "last_tick": st.meta.last_tick,
                "enabled": bool(st.meta.enabled),
                "body_online": bool(getattr(self.hooks, "body_online", False)),
                "seed": int(self.seed),
            },
            "now": {
                "slot_id": current.id,
                "slot_name": current.name,
                "kind": current.kind,
                "start": current.start,
                "end": current.end,
                "subject": subject_of_slot(day, current),
                "weekday": day.weekday(),
                "left_minutes": int(left),
                "progress": round(float(progress), 3),
                "at": _iso(now),
                "plan": plan,
                "home": bool(clock.is_home_plan(plan)),
                # 今天几点起、今晚几点睡、这个点是谁定的（auto/llm/manual）
                "rhythm": self._rhythm_view(day),
            },
            "needs": st.needs.to_dict(),
            "tags": list(st.self_state.tags),
            "today": {
                "events": list(reversed(today_rows)),
                "timeline": timeline,
                "meals": meals,
            },
            "week": {
                "days": week_days,
                "week_no": int(week_no),
                "exam_days": calendar_mod.exam_days_in_week(st, week_no),
            },
            "exams": [e.to_dict() for e in st.exams],
            "people": [
                {
                    "id": n.id,
                    "name": n.name,
                    "role": n.role,
                    # 性别与称谓：WebUI 与叙事层都要用；「用户」自己也算一条（is_user）
                    "gender": n.gender,
                    "is_user": str(n.id) == USER_NPC_ID,
                    "pronoun": pronoun_of(n.gender, "你" if str(n.id) == USER_NPC_ID else ""),
                    "closeness": round(float(n.closeness), 3),
                    "debt": round(float(n.debt), 3),
                    "grudge": round(float(n.grudge), 3),
                    "favor": round(float(n.favor), 3),
                    "conflict_level": int(n.conflict_level),
                    "last_line": (n.memory[-1] if n.memory else ""),
                }
                for n in st.npcs
            ],
            "memories": [m.to_dict() for m in st.memory[-60:]],
            "recall": None,
            "rules": {
                "late": int(st.rules.late_count),
                "absent": int(st.rules.absent_count),
                "violation": int(st.rules.violation_count),
                "talks": int(st.rules.teacher_talks),
                "best_rank": int(st.rules.best_rank),
                "worst_rank": int(st.rules.worst_rank),
                "last_rank": int(st.rules.last_rank),
            },
            "llm": self._llm_view(),
            "actions": self._actions(),
        }

    def _rhythm_view(self, day: date) -> Dict[str, Any]:
        """今天/今晚的作息，给 WebUI 与排障用。取不到就给空字典，前端照样能画。"""
        try:
            return rhythm_mod.describe(self.state, day, self.cfg)
        except Exception:  # noqa: BLE001
            return {}

    def _llm_view(self) -> Dict[str, Any]:
        enabled = _cfg_branch(self.cfg, "llm", "enabled", True)
        limit = _cfg_branch(self.cfg, "llm", "daily_limit", 40)
        today = date.today().isoformat()
        used = self._llm_used if self._llm_day == today else 0
        try:
            limit_value = int(limit)
        except (TypeError, ValueError):
            limit_value = 40
        return {
            "enabled": bool(enabled),
            "used_today": int(used),
            "limit": max(0, limit_value),
        }

    @staticmethod
    def _actions() -> List[Dict[str, Any]]:
        """干预动作：代价写死在文案里（WebUI 的抽屉靠它渲染按钮）。"""
        return [
            {"id": "ask_leave", "label": "请假一天", "cost": "课业与月考准备受损",
             "enabled": True, "reason": ""},
            {"id": "grind_night", "label": "熬夜刷题", "cost": "睡债 +，明早迟到概率上升",
             "enabled": True, "reason": ""},
            {"id": "skip_study", "label": "翘晚自习", "cost": "违纪风险，情绪可能回升",
             "enabled": True, "reason": ""},
            {"id": "eat_expensive", "label": "食堂点贵的", "cost": "花钱换饭量与情绪",
             "enabled": True, "reason": ""},
        ]


#: 配置对象的章节顺序（config.world / config.engine / config.llm / config.voice）
_SECTIONS = ("world", "engine", "llm", "voice", "body", "plugin")


def _cfg_get(cfg: Any, key: str, default: Any = None) -> Any:
    """取配置项：顶层字段优先，其次按章节往下找。脏配置一律返回默认值。"""
    if cfg is None:
        return default
    if isinstance(cfg, dict):
        if key in cfg:
            return cfg[key]
        for name in _SECTIONS:
            sub = cfg.get(name)
            if isinstance(sub, dict) and key in sub:
                return sub[key]
        return default
    if hasattr(cfg, key):
        return getattr(cfg, key)
    for name in _SECTIONS:
        sub = getattr(cfg, name, None)
        if sub is not None and hasattr(sub, key):
            return getattr(sub, key)
    return default


def _cfg_branch(cfg: Any, section: str, key: str, default: Any = None) -> Any:
    """按章节精确定位（同名键在不同章节含义不同，例如 enabled）。"""
    if cfg is None:
        return default
    if isinstance(cfg, dict):
        sub = cfg.get(section)
        if isinstance(sub, dict) and key in sub:
            return sub[key]
        return cfg.get("%s_%s" % (section, key), default)
    sub = getattr(cfg, section, None)
    if sub is not None and hasattr(sub, key):
        return getattr(sub, key)
    return getattr(cfg, "%s_%s" % (section, key), default)


# ---------------------------------------------------------------- 冒烟

if __name__ == "__main__":  # pragma: no cover - 手动冒烟用
    import sys

    def _smoke(days: int = 30, seed: int = 12345, difficulty: str = "normal") -> int:
        state = WorldState()
        state.meta.seed = seed
        state.meta.difficulty = difficulty
        state.career.semester_start = "2026-09-07"
        state.career.day_no = 1
        state.career.week_no = 1
        state.meta.last_tick = "2026-09-07T06:00:00"
        engine = Engine(state)
        begin = datetime(2026, 9, 7, 6, 0)
        total_events = 0
        bad = 0
        for i in range(days):
            day_events = []
            # 四个观察点，间隔都 <= 12h，走「逐格结算」分支（真实使用节奏：
            # 聊天来了、WebUI 轮询都会推一次）
            for moment in (9, 13, 18, 23):
                res = engine.catch_up(begin + timedelta(days=i, hours=moment - 6))
                day_events.extend(res.events)
            total_events += len(day_events)
            needs = state.needs
            values = [needs.sleep_debt, needs.fatigue, needs.hunger, needs.stress,
                      needs.mood, needs.health, needs.focus]
            if any(v < 0.0 or v > 1.0 for v in values):
                bad += 1
            kinds = "/".join(sorted({e.kind for e in day_events})) or "-"
            print(
                "%s %s 第%02d周 %-10s 事件%2d [%s] 睡债%.2f 疲%.2f 饿%.2f 压%.2f 情%.2f 专%.2f 钱%.0f"
                % (
                    (begin + timedelta(days=i)).strftime("%m-%d"),
                    timetable.WEEKDAY_LABEL[(begin + timedelta(days=i)).weekday()],
                    engine._week_no_for(begin.date() + timedelta(days=i)),
                    calendar_mod.semester_label(state.career.term),
                    len(day_events), kinds,
                    needs.sleep_debt, needs.fatigue, needs.hunger, needs.stress,
                    needs.mood, needs.focus, needs.money,
                )
            )
        snapshot = engine.snapshot()
        print("-" * 100)
        print("总事件 %d，回忆 %d，标签 %s" % (total_events, len(state.memory), state.self_state.tags))
        print("快照键：%s" % sorted(snapshot.keys()))
        print("越界天数：%d" % bad)
        return 0 if bad == 0 else 1

    sys.exit(_smoke())

__all__ = [
    "CATCHUP_MAX_HOURS", "COMPRESS_DAYS", "SLOT_EFFECTS", "TickResult", "Hooks", "Engine",
]
