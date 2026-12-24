# -*- coding: utf-8 -*-
"""SimWorld：把引擎、仿真层、表达层、身体桥接成一个可以跑的「世界」。

为什么需要它：
- core.engine 只管「时间推进 + 事件骨架」，它不知道 sim/* 存在；
- sim/* 全是纯函数，需要一个统一的地方把它们挂到 engine 的 Hooks 上；
- 插件入口（plugin.py）和冒烟脚本都不该重复这段接线。

关键约束：
- **同步推进、异步落地**：engine.catch_up() 是同步的，但写回身体（RPC）和 LLM 润色是异步的。
  所以 tick() 只把「要写回的东西」排进队列，由调用方 await flush() 真正执行。
  这样 engine 不用变 async，也不会在同步路径上偷偷 await。
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

try:  # 宿主按包加载
    from ..sim import memory as memory_mod
    from ..sim import physiology, relations, rules
except ImportError:  # pragma: no cover - 单测/冒烟以插件目录为根
    from sim import memory as memory_mod
    from sim import physiology, relations, rules

#: 这三个模块是并行开发期后到的：缺了就自动跳过相关能力，不让整棵树挂掉。
#: 落地之后它们会自然接上（launch 时不需要改任何配置）。
klass_mod: Any = None
evolution_mod: Any = None
beats_mod: Any = None
home_life_mod: Any = None

try:
    try:
        from ..sim import evolution as evolution_mod
        from ..sim import home_life as home_life_mod
        from ..sim import klass as klass_mod
        from . import beats as beats_mod
        from . import clock
    except ImportError:
        from sim import evolution as evolution_mod
        from sim import home_life as home_life_mod
        from sim import klass as klass_mod
        from core import beats as beats_mod
        from core import clock
except ImportError:  # pragma: no cover
    pass

from . import rng as rng_mod
from . import rhythm as rhythm_mod
try:
    from . import wake as wake_mod
except ImportError:  # pragma: no cover
    from core import wake as wake_mod
from .stages import stage_of_state
try:
    from ..sim import campus_runtime
except ImportError:
    from sim import campus_runtime
try:
    from ..sim import holiday_life as holiday_life_mod
    from . import calendar as calendar_mod
except ImportError:  # pragma: no cover
    from sim import holiday_life as holiday_life_mod
    from core import calendar as calendar_mod
from .engine import Engine, Hooks, TickResult
from .models import LifeEvent, WorldState, now_iso

log = logging.getLogger(__name__)

#: 每天各类事件的封顶。判定层可以很活跃，但一天写成几十条就不是日记是弹幕了。
MAX_BEAT_SHELLS_PER_DAY = 8     # 需要叙事的异常
MAX_KLASS_EVENTS_PER_DAY = 6    # 班委/网管/搞笑担当搞出来的事
#: 每天最多让模型重写几条自由时间的事（其余保留模板句）
MAX_LIFE_NARRATE_PER_FLUSH = 3

#: 困难档周日返校那天，晚上这几段人已经回到学校了（其余时辰还在家）
ON_CAMPUS_SLOT_IDS = frozenset({
    "return", "dinner", "evening_free", "study_1", "break_evening", "study_2",
    "cleaning_daily", "wash", "dorm", "before_sleep", "sleep_late",
})
#: 纯过渡时段：走路、洗漱、睡前。没人在这里发生故事，社交与班级事件都不该落进来。
SOCIAL_SLOT_BLOCK = frozenset({
    "commute", "commute_home", "wash", "before_sleep", "sleep", "sleep_late",
})

#: 这些时段没有「内容」可写：通勤、到校、洗漱、睡前、值日。给它们叙事只会产出废话。
SHELL_SLOT_BLOCK = frozenset({
    "sleep", "sleep_late", "wake", "morning_exercise", "commute", "arrive",
    "wash", "dorm", "before_sleep", "cleaning_daily", "after_school",
    "commute_home", "home_evening", "return", "free_am", "free_pm",
    "free_evening", "free_night", "breakfast",
})


@dataclass
class WorldHooks(Hooks):
    """把 sim/* 挂到引擎的钩子上。任何一段出错都不许把整轮推进带崩。"""

    seed: int = 0
    errors: List[str] = field(default_factory=list)
    writeback_queue: List[Dict[str, Any]] = field(default_factory=list)
    #: 本轮想交给 LLM 重写的 (Beat, 事件壳) 对（丰富模式才会落地）
    narrate_queue: List[tuple] = field(default_factory=list)
    #: 本轮自由时间里「值得写成她自己的话」的事件（见 voice/life_narrative）
    life_queue: List[Any] = field(default_factory=list)
    #: 每天各类事件的计数，用来压住「一天 50 条」的爆炸
    day_counts: Dict[str, int] = field(default_factory=dict)
    #: 本轮判定出的 beat（WebUI 与排障用）
    beats_this_tick: List[Any] = field(default_factory=list)
    #: SimWorld 反向引用（拿时段课表用），由 SimWorld.__init__ 注入
    world: Any = None

    # ---------------------------------------------------------------- 小工具

    def _today(self, state: WorldState):
        try:
            return datetime.fromisoformat(str(state.meta.last_tick)).date()
        except (TypeError, ValueError):
            return datetime.now().date()

    def _subject_of(self, state: WorldState, slot, day=None) -> Optional[str]:
        """这一节上什么课：问引擎要（它握着周课表）。day 必须是被结算的那一天。"""
        try:
            if self.world is None:
                return None
            return self.world.engine._subject_of(day or self._today(state), slot)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _is_transit(slot) -> bool:
        """路上那几个时段：走路就是走路，不塞「在家躺床上」。"""
        return str(getattr(slot, "id", "")) in (
            "commute", "commute_home", "return", "wake", "morning_exercise")

    def _allow(self, key: str, limit: int, day) -> bool:
        """当天某类事件还允许再出几条。计数键带日期，跨天自动归零。"""
        k = f"{day}:{key}"
        used = int(self.day_counts.get(k, 0))
        if used >= limit:
            return False
        self.day_counts[k] = used + 1
        return True

    def _beat_shell(self, state: WorldState, slot, subject, beat) -> Optional[LifeEvent]:
        """把 beat 包成一条「待叙事」的事件壳。

        先塞一句模板文本兜底：万一 LLM 失败、或者这一轮没来得及润色，
        这条事件仍然是可读的，回忆里也不会是一条空话。
        """
        templates = None
        narrative_mod = None
        try:
            try:
                from ..voice import narrative as narrative_mod
                from ..voice import templates
            except ImportError:  # pragma: no cover
                from voice import narrative as narrative_mod
                from voice import templates
        except Exception:  # noqa: BLE001
            pass

        actors: List[str] = []
        for a in getattr(beat, "actors", []) or []:
            actors.append(str(a.get("name")) if isinstance(a, dict) else str(a))

        cues = dict(getattr(beat, "cues", {}) or {})
        ev = LifeEvent(
            at=str(state.meta.last_tick or now_iso()),
            slot=str(getattr(slot, "id", "")),
            kind=str(getattr(beat, "kind", "生活") or "生活"),
            subject=subject,
            actors=actors,
            valence=float(getattr(beat, "valence", 0.0) or 0.0),
            text="",
            tags=[str(t) for t in (cues.get("tags") or [])],
            # meta 会进 state.recent 并被 json 持久化，所以只能放纯 JSON 结构
            meta={"beat": beat.to_dict() if hasattr(beat, "to_dict") else {},
                  "anomaly": cues.get("anomaly"), "rich": True},
            weight=round(0.6 + float(getattr(beat, "intensity", 0.0) or 0.0), 2),
        )
        # 兜底文案优先用叙事层的 fallback（它对每种 anomaly 都有专门措辞），
        # 拿不到再退回通用模板——绝不能留空，回忆里不能是一条空话。
        if narrative_mod is not None:
            try:
                ev.text = str(narrative_mod.fallback(beat, state) or "")
            except Exception:  # noqa: BLE001
                ev.text = ""
        if not ev.text and templates is not None:
            try:
                ev.text = str(templates.render(ev, state) or "")
            except Exception:  # noqa: BLE001
                ev.text = ""
        return ev

    # --- 每个时段
    def on_slot(self, state: WorldState, slot, events: List[LifeEvent], r,
                day=None) -> List[LifeEvent]:
        extra: List[LifeEvent] = []
        today = day or self._today(state)
        self._slot_day = today
        subject = self._subject_of(state, slot, today)
        slot_id = str(getattr(slot, "id", ""))

        # 初高中/大学：走各自的校园运行层。高中旧分支保持原样；初中的低压是
        # 真的少管一点，大学更不套用高中有班主任盯着的那套制度。
        stage = stage_of_state(state)
        day_bounds = None
        if self.world is not None and hasattr(self.world, "engine"):
            try:
                day_bounds = self.world.engine._bounds(today)
            except Exception:  # noqa: BLE001
                day_bounds = None
        # 餐食位置由校园层统一裁决（需要先算好各分支的 in_school 与作息 bounds）。
        if stage != "senior":
            try:
                plan = rhythm_mod.plan_of(state, today, getattr(self.world, "cfg", None))
            except Exception:
                plan = clock.PLAN_WEEKEND
            home_day = clock.is_home_plan(plan)
            kind = str(getattr(slot, "kind", ""))
            if stage == "college":
                # 住校日的食堂/教室/晚间宿舍都可由校园层安排；上课日不是早八就是
                # 自己选课，没课的日子人在不在寝室、图书馆或校外由事件本身决定。
                in_school = bool(not home_day and kind not in ("sleep",))
            else:
                in_school = bool(plan == clock.PLAN_TEACHING and (kind in ("class", "break", "meal", "study") or (kind == clock.KIND_REST and slot_id == "nap")))
            # 大学和初中都必须先赋值，否则生理层整段会被异常捕获悄悄跳过。
            if kind == clock.KIND_MEAL:
                physiology_home = campus_runtime.meal_at_home(state, slot, stage=stage,
                    difficulty=self._difficulty(state), bounds=day_bounds)
            else:
                physiology_home = not in_school
            ok = slot_id not in SOCIAL_SLOT_BLOCK
            for name, func in (
                ("physiology", lambda: physiology.settle(state, slot, r, at_home=physiology_home)),
                ("relations", lambda: relations.maybe_event(state, slot, subject, r, at_home=not in_school, stage=stage)
                 if ok and kind in ("break", "meal", "free") else []),
            ):
                try:
                    extra.extend(func() or [])
                except Exception as exc:  # noqa: BLE001
                    self.errors.append(f"on_slot/{name}: {type(exc).__name__}: {exc}")
            try:
                generated = list(campus_runtime.generate(state, slot, r, stage=stage,
                                                       difficulty=self._difficulty(state), in_school=in_school) or [])
                # 三餐及饭后用药已由生理层统一结算；校园层只补课程/课间/放学/宿舍等剧情。
                campus_events = [ev for ev in generated if not (((ev.meta or {}).get("campus") or {}).get("category") == "meal")]
                leisure = []
                if campus_events and home_life_mod is not None:
                    info = dict(((campus_events[0].meta or {}).get("campus") or {}))
                    category = str(info.get("category") or "")
                    raw_place = str(info.get("place") or "")
                    take_intent = category == "interest" or (stage != "junior" or "家" in raw_place)
                    if category in ("free", "interest", "after_school") and take_intent:
                        # 固定句池负责有铃声/断电等边界的校园段落。初中在校的放学、
                        # 社团仍留在校园，不能把在家看书、趴沙发的句子搬进教室；到家
                        # 后的自由时间才交给 intent。大学整段自由支配时间都走 intent。
                        if "宿舍" in raw_place:
                            place, env, at_home = "宿舍", "dorm", False
                        elif "家" in raw_place:
                            place, env, at_home = "家", "home", True
                        elif "校内" in raw_place and stage == "college":
                            place, env, at_home = "大学校园及周边", "campus", False
                        elif "校园" in raw_place:
                            place, env, at_home = "校园及周边", "campus", False
                        else:
                            place, env, at_home = "校园及周边", "campus", False
                        try:
                            produced = list(home_life_mod.generate(
                                state, slot, r,
                                now_iso=str(state.meta.last_tick or now_iso()),
                                place=place,
                                minutes=int(getattr(slot, "minutes", 0) or 0),
                                home=at_home, stage=stage,
                                difficulty=self._difficulty(state), environment=env,
                            ) or [])
                            for ev in produced:
                                if isinstance(ev.meta, dict):
                                    ev.meta["campus"] = {
                                        "stage": stage, "slot_id": slot_id,
                                        "slot_name": str(getattr(slot, "name", "") or ""),
                                        "category": category, "place": place,
                                        "home": at_home,
                                        "tone": "大学日常" if stage == "college" else "青春日常",
                                    }
                                    ev.meta["narrative"] = {
                                        "scene": "free", "place": place,
                                        "tone": ev.meta["campus"]["tone"],
                                    }
                            if produced:
                                leisure = produced
                        except Exception as exc:  # noqa: BLE001
                            self.errors.append(f"on_slot/leisure: {type(exc).__name__}: {exc}")
                if leisure:
                    extra.extend(leisure)
                    self.life_queue.extend(leisure)
                else:
                    for ev in campus_events:
                        if not isinstance(ev.meta, dict):
                            continue
                        if not in_school:
                            ev.meta.setdefault("home", True)
                        info = ev.meta.get("campus") or {}
                        if info.get("category") in ("free", "interest", "after_school"):
                            # 校园层的固定剧情也是实际选出来的活动；给它保留
                            # 明说出口的行动与来源，日程记录就不用猜。
                            ev.meta.setdefault("action", ev.text)
                            ev.meta.setdefault("intent", {
                                "source": "campus_runtime",
                                "tag": str(info.get("category") or "free"),
                                "label": str(info.get("tone") or "校园日常"),
                            })
                    extra.extend(campus_events)
                    self.life_queue.extend(campus_events)
            except Exception as exc:  # noqa: BLE001
                self.errors.append(f"on_slot/campus: {type(exc).__name__}: {exc}")
            # 假期社交与春节链：真实 NPC（妈妈/同学）在初中/大学的在家假期也能触发
            is_holiday_home = bool(
                calendar_mod.holiday_name(today) and not in_school
                and str(getattr(slot, "kind", "")) == clock.KIND_FREE
                and slot_id not in SOCIAL_SLOT_BLOCK
            )
            if is_holiday_home:
                try:
                    extra.extend(relations.maybe_event(
                        state, slot, subject, r, at_home=True, stage=stage, holiday=True,
                    ) or [])
                except Exception as exc:  # noqa: BLE001
                    self.errors.append(f"on_slot/holiday_rel: {type(exc).__name__}: {exc}")
            if holiday_life_mod is not None:
                try:
                    extra.extend(holiday_life_mod.on_slot(
                        state, slot, rng_mod.rng_for(self.seed, str(slot.id), "holiday_cny"),
                        day=today, stage=stage,
                    ) or [])
                except Exception as exc:  # noqa: BLE001
                    self.errors.append(f"on_slot/holiday_cny: {type(exc).__name__}: {exc}")
            return extra

        # 今天用哪张表：上课日 / 在家的周末 / 周日返校。制度只管在校那一段。
        try:
            plan = rhythm_mod.plan_of(state, today, getattr(self.world, "cfg", None))
        except Exception as exc:  # noqa: BLE001
            plan = ""
            self.errors.append(f"on_slot/plan: {type(exc).__name__}: {exc}")
        home_day = clock.is_home_plan(plan)
        boarding = clock.is_boarding(getattr(state.meta, "difficulty", ""))
        # 放学后是照制度上晚自习，还是回家自己安排（走读生才有得选）。
        evening = clock.EVENING_SCHOOL
        if plan == clock.PLAN_TEACHING and not boarding:
            try:
                evening = rhythm_mod.evening_of(state, today, getattr(self.world, "cfg", None))
            except Exception as exc:  # noqa: BLE001
                self.errors.append(f"on_slot/evening: {type(exc).__name__}: {exc}")
        after_school_home = bool(
            plan == clock.PLAN_TEACHING and evening == clock.EVENING_LOOSE
            and int(getattr(slot, "start_min", 0) or 0) >= clock.LOOSE_CUT_MIN)
        # 「在学校」= 制度还在起作用的那段时间：
        #   上课日：白天到放学前；走读生放学后的自由时间是家里的，不算在校；
        #   住宿生的自由时间在宿舍/教室，仍算在校；
        #   周日返校那天的晚段，人已经回到学校了。
        # 走读生到校前仍在家：起床、在家吃早饭都不能按“在校”送进食堂。
        # 住宿生例外，清晨已经在学校生活区；到校门槛只约束走读两档。
        reached_school = bool(boarding or int(getattr(slot, "start_min", 0) or 0) >= clock.SCHOOL_ARRIVAL_MIN)
        in_school = bool(
            (plan == clock.PLAN_TEACHING and reached_school
             and (str(getattr(slot, "kind", "")) != clock.KIND_FREE or boarding)
             and not after_school_home)
            or (plan == clock.PLAN_WEEKEND_RETURN and slot_id in ON_CAMPUS_SLOT_IDS)
        )
        # 高中沿用原走读/住校判定；餐食口径与校园层及日程预览共用同一个 helper，
        # 避免「07:00 还没出门，却被安排在学校食堂吃早饭」的两套真相。
        physiology_home = (
            campus_runtime.meal_at_home(state, slot, stage=stage,
                difficulty=self._difficulty(state), bounds=day_bounds)
            if str(getattr(slot, "kind", "")) == clock.KIND_MEAL else not in_school
        )

        # 周末以前完全没有关系事件（social_ok = not home_day），等于整天只有她一个人。
        # 现在不按「是不是在家的一天」一刀切：在家的日子照样有人——家里人当面说，
        # 同学隔着手机说。具体措辞由 relations 按 at_home 分池，不会串到学校场景。
        social_ok = slot_id not in SOCIAL_SLOT_BLOCK
        for name, func in (
            ("physiology", lambda: physiology.settle(state, slot, r, at_home=physiology_home)),
            ("rules", lambda: rules.check_slot(state, slot, r) if in_school else []),
            ("relations", lambda: relations.maybe_event(
                state, slot, subject, r, at_home=not in_school,
                holiday=bool(calendar_mod.holiday_name(today))) if social_ok else []),
        ):
            try:
                extra.extend(func() or [])
            except Exception as exc:  # noqa: BLE001
                self.errors.append(f"on_slot/{name}: {type(exc).__name__}: {exc}")

        # 自由时间：只给趋势 + 随机，不排剧本。
        # 走读生离校后家里那几个小时、周末整天，都走这条路。
        if (home_life_mod is not None
                and str(getattr(slot, "kind", "")) == "free"
                and not self._is_transit(slot)):
            try:
                produced = list(home_life_mod.generate(
                    state, slot, r,
                    now_iso=str(state.meta.last_tick or now_iso()),
                    place=clock.home_place(getattr(state.meta, "difficulty", "")),
                    minutes=int(getattr(slot, "minutes", 0) or 0),
                    home=not in_school,
                ) or [])
                extra.extend(produced)
                # 自由时间是「主动生成」的主战场：这些事件会被叙事层写成她自己的话
                self.life_queue.extend(p for p in produced if isinstance(p, LifeEvent))
            except Exception as exc:  # noqa: BLE001
                self.errors.append(f"on_slot/home_life: {type(exc).__name__}: {exc}")

        # 班级事件只在校内发生：走读生离校后的自由时段不该冒出
        # 「拿着名单在教室里检查值日」这种句子。
        if klass_mod is not None and social_ok and in_school:
            try:
                produced = list(klass_mod.maybe_event(state, slot, subject, r) or [])
                if produced and self._allow("klass", MAX_KLASS_EVENTS_PER_DAY, self._today(state)):
                    extra.extend(produced)
            except Exception as exc:  # noqa: BLE001
                self.errors.append(f"on_slot/klass: {type(exc).__name__}: {exc}")

        # 班会 / 大扫除 / 值日：这三类不是学科课，内容由班级负责
        if klass_mod is not None and in_school:
            try:
                if str(subject or "") == "班会":
                    extra.extend(klass_mod.class_meeting_event(state, self._today(state), r) or [])
                elif str(subject or "") == "大扫除":
                    extra.extend(klass_mod.cleaning_event(state, self._today(state), r) or [])
                elif slot_id == "cleaning_daily":
                    extra.extend(klass_mod.cleaning_event(state, self._today(state), r) or [])
            except Exception as exc:  # noqa: BLE001
                self.errors.append(f"on_slot/klass_special: {type(exc).__name__}: {exc}")

        # 春节链与假期收心节点：直接进 extra，不进 LLM 重写队列，保证文案与金额不被改写
        if holiday_life_mod is not None:
            try:
                extra.extend(holiday_life_mod.on_slot(
                    state, slot, rng_mod.rng_for(self.seed, str(slot.id), "holiday_cny"),
                    day=today, stage=stage,
                ) or [])
            except Exception as exc:  # noqa: BLE001
                self.errors.append(f"on_slot/holiday_cny: {type(exc).__name__}: {exc}")

        # 不在学校：给这一格产出的事件打上「在家」标记。
        # 后面渲染话术、润色 prompt 都靠它把学校那套词（课间、教室、小卖部、
        # 上课铃）换成家里的说法——不然周末/放学后也会被写成「课间聊了两句」。
        if not in_school:
            for ev in extra:
                meta = getattr(ev, "meta", None)
                if isinstance(meta, dict):
                    meta.setdefault("home", True)

        # 启发式判定：引擎只判断「这节有没有事」，具体内容留给叙事层。
        # 不在学校就不判：那套 cues 锚的是课、老师、课间，在家里只会写出学校剧情。
        try:
            if beats_mod is None or not in_school:
                return extra
            # today 必须传，否则离线补算时 cues["weekday"] 会落到系统当天
            beats = beats_mod.judge(state, slot, subject, r, today=today) or []
            self.beats_this_tick.extend(beats)
            beats_mod.apply_to_state(state, beats)
            # 叙事壳每天封顶：异常再多也不该把一天写成五十条日记
            for beat in beats:
                if not getattr(beat, "needs_llm", False):
                    continue
                # 通勤/到校/洗漱这类槽没有内容可写：给它们叙事只会产出废话
                if str(getattr(slot, "id", "")) in SHELL_SLOT_BLOCK:
                    continue
                if not self._allow("beat_shell", MAX_BEAT_SHELLS_PER_DAY, self._today(state)):
                    break
                shell = self._beat_shell(state, slot, subject, beat)
                if shell is not None:
                    extra.append(shell)
                    self.narrate_queue.append((beat, shell))
        except Exception as exc:  # noqa: BLE001
            self.errors.append(f"on_slot/beats: {type(exc).__name__}: {exc}")

        return extra

    def _difficulty(self, state: WorldState) -> str:
        return clock.normalize_difficulty(getattr(getattr(state, "meta", None), "difficulty", "normal"))

    # --- 每天
    def on_day(self, state: WorldState, day, r) -> List[LifeEvent]:
        extra: List[LifeEvent] = []
        try:
            if stage_of_state(state) == "senior":
                extra.extend(rules.daily_roll(state, day, r) or [])
        except Exception as exc:  # noqa: BLE001
            self.errors.append(f"on_day/roll: {type(exc).__name__}: {exc}")
        try:
            relations.daily_drift(state, r)
        except Exception as exc:  # noqa: BLE001
            self.errors.append(f"on_day/drift: {type(exc).__name__}: {exc}")
        # 人格演化：兴趣漂移、萌芽、偏科形成/消退
        try:
            if evolution_mod is not None:
                # day 必须显式传入：日结发生在结算日结束后的下一天零点，
                # tick_day 若从 last_tick 取日期，会把结算日的演化算到次日（周日变周一、
                # 在家变在走廊）。
                extra.extend(evolution_mod.tick_day(state, r, day=day) or [])
        except Exception as exc:  # noqa: BLE001
            self.errors.append(f"on_day/evolution: {type(exc).__name__}: {exc}")
        return extra

    # --- 写回身体：只排队，不在这里 await
    def on_writeback(self, state: WorldState, events: List[LifeEvent]) -> None:
        try:
            actions = physiology.plan_writeback(state, events) or []
        except Exception as exc:  # noqa: BLE001
            self.errors.append(f"writeback/plan: {type(exc).__name__}: {exc}")
            return
        self.writeback_queue.extend(a for a in actions if isinstance(a, dict))

    # --- 润色：同步位置只做模板兜底，真润色在 flush() 里做
    def polish(self, events: List[LifeEvent], state: WorldState) -> List[LifeEvent]:
        return events


class SimWorld:
    """一个可运行的世界。拥有 state，串起 engine + sim，对外只暴露少数几个动作。"""

    def __init__(self, state: WorldState, *, seed: Optional[int] = None,
                 bridge: Any = None, cfg: Any = None):
        self.state = state
        self.seed = int(state.meta.seed if seed is None else seed)
        if not self.state.meta.seed:
            self.state.meta.seed = self.seed
        self.bridge = bridge
        self.cfg = cfg
        #: 上一次上报给身体的 (室内?, 地点)，用来去重
        self._last_env: Optional[tuple] = None
        self.hooks = WorldHooks(seed=self.seed, world=self)
        self.engine = Engine(state, hooks=self.hooks, seed=self.seed, cfg=cfg)
        self.last_tick_result: Optional[TickResult] = None
        self._roster_ready = False
        self.wake = wake_mod.WakeState(hold_minutes=self._wake_hold_minutes())

    # ---------------------------------------------------------------- 生命周期

    def ensure_roster(self) -> None:
        """关系网、班级、兴趣都只建一次；老存档缺哪块就补哪块。"""
        if self._roster_ready:
            return
        # ensure_roster 本身幂等：不能只看 npcs 是否为空——老存档「有 NPC、
        # 但没有用户这一条」正是在这里被补上的（用户条目随性别改造一起进来的）。
        try:
            relations.ensure_roster(self.state, self.seed)
        except Exception as exc:  # noqa: BLE001
            self.hooks.errors.append(f"ensure_roster: {type(exc).__name__}: {exc}")
        if not self.state.klass and klass_mod is not None:
            try:
                klass_mod.ensure_class(self.state, self.seed)
            except Exception as exc:  # noqa: BLE001
                self.hooks.errors.append(f"ensure_class: {type(exc).__name__}: {exc}")
        if evolution_mod is not None:
            try:
                evolution_mod.ensure(self.state, self.seed)
            except Exception as exc:  # noqa: BLE001
                self.hooks.errors.append(f"evolution.ensure: {type(exc).__name__}: {exc}")
        self._roster_ready = True

    # ---------------------------------------------------------------- 推进

    def _sync_body_flag(self) -> None:
        """把桥的真实可用性写回钩子——WebUI 的「身体桥接」那一行读的就是它。

        踩过的坑：Hooks.body_online 原来只声明、从不赋值，于是面板永远显示
        「本地影子模型」，哪怕桥早就连上了。真实状态没人写，显示就不可能对。
        """
        try:
            now_value = bool(getattr(self.bridge, "available", False))
            changed = now_value != getattr(self.hooks, "body_online", False)
            self.hooks.body_online = now_value
        except Exception:  # noqa: BLE001 - 显示字段写不进去不该影响推进
            return
        # 状态变了就顺手刷新一次诊断文件：否则 link.json 里的 body_online
        # 会永远停在「上一次写文件时」的旧值，看着像没连上。
        if changed:
            hook = getattr(self, "on_link_change", None)
            if callable(hook):
                try:
                    hook()
                except Exception:  # noqa: BLE001
                    pass

    def tick(self, now: Optional[datetime] = None, origin: str = "catch_up", hold: Any = None) -> TickResult:
        """同步推进。hold 只用于饭点先问一句推荐，不改变其他时段的追平。"""
        self.ensure_roster()
        self._sync_body_flag()
        result = self.engine.catch_up(now, origin=origin, hold=hold)
        self.last_tick_result = result
        return result

    def settle_now(self, now: Optional[datetime] = None) -> TickResult:
        self.ensure_roster()
        result = self.engine.settlement(now)
        self.last_tick_result = result
        return result

    # ---------------------------------------------------------------- 被消息吵醒

    def _wake_hold_minutes(self) -> float:
        try:
            return float(getattr(getattr(self.cfg, "wake", None), "hold_minutes", 10) or 10)
        except Exception:  # noqa: BLE001
            return 10.0

    def is_sleeping(self, now: Optional[datetime] = None) -> bool:
        """当前作息是否处于睡觉时段（只读引擎快照，不改时间推进）。"""
        try:
            view = (self.engine.snapshot(now or datetime.now()) or {}).get("now", {}) or {}
            return str(view.get("kind") or "") == "sleep"
        except Exception:  # noqa: BLE001
            return False

    def wake_active(self, now: Optional[datetime] = None) -> bool:
        return self.wake.active(now or datetime.now())

    def wake_snapshot(self, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        return self.wake.as_dict(now or datetime.now())

    def wake_for_message(self, now: Optional[datetime] = None, *, stream_id: str = "",
                         stage: str = "unknown",
                         hold_minutes: Optional[float] = None) -> Dict[str, Any]:
        """目标私聊把睡着的她吵醒；窗口内再来消息只续期，不重复叠加情绪。"""
        moment = (now or datetime.now()).replace(microsecond=0)
        hold = self._wake_hold_minutes() if hold_minutes is None else float(hold_minutes)
        status = self.wake.trigger(moment, stage=stage, stream_id=stream_id,
                                   hold_minutes=hold)
        out: Dict[str, Any] = {
            "status": status,
            "stage": self.wake.stage,
            "woke_at": self.wake.woke_at.isoformat() if self.wake.woke_at else "",
            "until": self.wake.until.isoformat() if self.wake.until else "",
            "hold_minutes": self.wake.hold_minutes,
        }
        if status == "woke":
            out["applied"] = wake_mod.apply_effect_to_needs(self.state.needs, self.wake.stage)
            out["emotion"] = wake_mod.emotion_action(
                self.wake.stage,
                stream_id=stream_id,
                request_id="student-wake-%s-%d" % (stream_id[:24], int(moment.timestamp())),
            )
        return out

    def _wake_overlay(self, data: Dict[str, Any], moment: datetime) -> Dict[str, Any]:
        """醒来窗口内覆盖“此刻”视图：Planner/Replyer/WebUI 都不再显示在睡觉。"""
        info = self.wake.as_dict(moment)
        if not info or not isinstance(data, dict):
            return data
        now_view = data.get("now")
        if not isinstance(now_view, dict):
            return data
        until = self.wake.until or moment
        left_seconds = max(0.0, (until - moment).total_seconds())
        now_view["original_kind"] = now_view.get("kind")
        now_view["kind"] = "rest"
        now_view["slot_name"] = "刚被私聊消息吵醒"
        now_view["subject"] = ""
        now_view["start"] = self.wake.woke_at.strftime("%H:%M") if self.wake.woke_at else now_view.get("start", "")
        now_view["end"] = until.strftime("%H:%M")
        now_view["left_minutes"] = max(1, int(math.ceil(left_seconds / 60.0)))
        now_view["progress"] = 0.0
        now_view["wake"] = info
        data["wake"] = info
        return data

    async def flush(self, *, generate=None, polish_limit: int = 3) -> Dict[str, Any]:
        """把这一轮攒下的副作用真正执行：读身体、写身体、润色文本。

        - 读身体在推进**之前**做更合理，所以这里也顺手校正一次（幂等、有间隔）。
        - 写身体失败只记日志，不抛。
        - 润色只处理「值得说」的少量事件，其余保持模板。
        """
        out: Dict[str, Any] = {"wrote": [], "polished": 0, "read": False, "errors": []}

        # 0) 身体可能比我们晚加载：每轮都问一次「现在能用了没」。
        #    探针自带 TTL，不会真的每轮都打 RPC；一旦通了就自动接回来。
        await self._ensure_bridge()
        self._sync_body_flag()

        # 1) 读身体，校正 needs（拿不到就保持中性，绝不归零）
        if self.bridge is not None and getattr(self.bridge, "available", False):
            try:
                # 先报环境：身体只在室外让天气项生效，这一步晚一步就会整天判错
                out["env"] = await self._report_environment()

                readings = await self.bridge.read()
                if readings:
                    physiology.apply_body(self.state, readings)
                    # 生病 / 生理期 / 正在睡：needs 里放不下，但叙事层要用。
                    # 存进 evolution 的保留位（dict，序列化安全），键名固定。
                    flags = self.state.evolution.setdefault("body_flags", {})
                    for key in ("sick", "on_period", "sleeping"):
                        if key in readings:
                            flags[key] = bool(float(readings[key]) >= 0.5)
                    out["read"] = True
            except Exception as exc:  # noqa: BLE001
                out["errors"].append(f"read_body: {type(exc).__name__}: {exc}")

        # 2) 写回身体
        queue = self.hooks.writeback_queue
        if queue and self.bridge is not None and getattr(self.bridge, "available", False):
            try:
                out["wrote"] = await self.bridge.write(queue)
            except Exception as exc:  # noqa: BLE001
                out["errors"].append(f"write_body: {type(exc).__name__}: {exc}")
        self.hooks.writeback_queue = []

        # 3) 丰富模式：把「这节课到底发生了什么」交给叙事层写
        out["narrated"] = 0
        if generate is not None and self.hooks.narrate_queue:
            try:
                try:
                    from ..voice import narrative
                except ImportError:  # pragma: no cover
                    from voice import narrative
                pairs = list(self.hooks.narrate_queue)[:8]
                beats = [b for b, _ in pairs]
                texts = await narrative.narrate(
                    beats, self.state, generate,
                    enabled=bool(getattr(getattr(self.cfg, "llm", None), "rich_mode", False)),
                    limit=6,
                ) or []
                out["narrated"] = self._apply_narration(pairs, texts)
            except Exception as exc:  # noqa: BLE001 - 叙事失败必须退回模板，不能中断推进
                out["errors"].append(f"narrate: {type(exc).__name__}: {exc}")
            self.hooks.narrate_queue = []

        # 3.5) 自由时间：把「在家的这件小事」写成她自己的话。
        #      和上面的课堂叙事分开：那套 prompt 锚在科目/老师上，用在这儿只会串味。
        out["life_narrated"] = 0
        if generate is not None and self.hooks.life_queue:
            try:
                try:
                    from ..voice import life_narrative
                except ImportError:  # pragma: no cover
                    from voice import life_narrative
                items = list(self.hooks.life_queue)[:MAX_LIFE_NARRATE_PER_FLUSH]
                rich = bool(getattr(getattr(self.cfg, "llm", None), "rich_mode", False))
                texts = await life_narrative.narrate(
                    items, self.state, generate,
                    enabled=rich, limit=MAX_LIFE_NARRATE_PER_FLUSH,
                ) or []
                out["life_narrated"] = self._apply_rewrites(
                    [(str(getattr(e, "at", "")), str(getattr(e, "text", ""))) for e in items],
                    texts,
                )
            except Exception as exc:  # noqa: BLE001 - 叙事失败必须退回模板，不能中断推进
                out["errors"].append(f"life_narrate: {type(exc).__name__}: {exc}")
            self.hooks.life_queue = []

        # 4) 润色最近的事件文本（LLM 失败自动回退模板，见 voice.narration）
        if generate is not None and self.last_tick_result is not None:
            events = [
                e for e in (self.last_tick_result.events or [])
                if getattr(e, "text", "")
                and not (isinstance(getattr(e, "meta", None), dict)
                         and e.meta.get("free_time"))   # 自由时间已由 3.5) 写过，别再改一遍
            ]
            events.sort(key=lambda e: -float(getattr(e, "weight", 1.0) or 1.0))
            picked = events[:polish_limit]
            if picked:
                try:
                    try:
                        from ..voice import narration
                    except ImportError:  # pragma: no cover
                        from voice import narration
                    polished = await narration.polish(picked, self.state, generate)
                    out["polished"] = sum(
                        1 for a, b in zip(picked, polished or []) if getattr(a, "text", "") != getattr(b, "text", "")
                    )
                except Exception as exc:  # noqa: BLE001
                    out["errors"].append(f"polish: {type(exc).__name__}: {exc}")

        out["errors"].extend(self.hooks.errors)
        self.hooks.errors = []
        return out

    # ---------------------------------------------------------------- 只读视图

    async def _ensure_bridge(self) -> None:
        """身体若还没就绪，这一轮再探一次（TTL 内不会重复打 RPC）。"""
        bridge = self.bridge
        prober = getattr(bridge, "probe", None)
        if not callable(prober) or getattr(bridge, "available", False):
            return
        try:
            ok = await prober()
            hook = getattr(self, "on_link_change", None)
            if callable(hook):
                try:
                    hook()
                except Exception:  # noqa: BLE001
                    pass
            if ok:
                read_api = getattr(bridge, "_read_api", "")
                log.info("麦麦身体 已接上（读接口 %s）", read_api or "未知")
                self._last_env = None      # 环境状态要重新声明一次
                self.hooks.writeback_queue = []
        except Exception as exc:  # noqa: BLE001 - 探测失败照常走影子模型
            log.debug("身体探测失败：%s", exc)

    async def _report_environment(self) -> Dict[str, Any]:
        """把「室内还是室外、在哪」推给身体。只有变化时才发，避免每轮都敲一次 RPC。"""
        bridge = self.bridge
        reporter = getattr(bridge, "report_environment", None)
        if not callable(reporter):
            return {"skipped": "bridge 不支持"}
        try:
            try:
                from ..interfaces.life_state import build_life_state
            except ImportError:  # pragma: no cover
                from interfaces.life_state import build_life_state
            data = build_life_state(self.state, datetime.now().replace(microsecond=0),
                                    self.cfg)
        except Exception as exc:  # noqa: BLE001
            return {"error": "%s: %s" % (type(exc).__name__, exc)}
        cur = data.get("current") or {}
        indoor = cur.get("indoor")
        location = str(cur.get("location") or "")
        if indoor is None:
            return {"skipped": "生活状态没给 indoor"}
        key = (bool(indoor), location)
        if key == self._last_env:
            return {"unchanged": True, "indoor": bool(indoor), "location": location}
        receipt = await reporter(bool(indoor), location)
        if receipt.get("ok"):
            self._last_env = key
        return receipt

    def _apply_narration(self, pairs: List[tuple], texts: List[str]) -> int:
        """把叙事层写好的字符串回填到事件壳与对应回忆上。

        事件壳生成时就带了一句 fallback（用于兜底与回忆），这里：
        1. 替换事件对象的 text；
        2. 按 (时刻, 旧文本) 找回这一轮刚写进回忆的那条，一起换掉——
           否则记忆里留下的还是那句模板话。
        """
        if not pairs or not texts:
            return 0
        changed = 0
        pending: Dict[tuple, str] = {}
        for (beat, shell), text in zip(pairs, texts):
            new = str(text or "").strip()
            old = str(getattr(shell, "text", "") or "")
            if not new or new == old:
                continue
            pending[(str(getattr(shell, "at", "")), old)] = new
            shell.text = new
            changed += 1
        if not pending:
            return 0
        for entry in list(getattr(self.state, "memory", []) or []):
            key = (str(getattr(entry, "at", "")), str(getattr(entry, "text", "")))
            if key in pending:
                entry.text = pending[key]
        return changed

    def _absorb_narration(self, rewritten: List[LifeEvent]) -> int:
        """把叙事层写好的文本落到事件与回忆上。

        事件壳在生成时已经带了一句模板文本（用于兜底与回忆），这里做两件事：
        1. 替换 tick 结果里对应事件对象的 text；
        2. 按 (时刻, 旧文本) 找回这一轮刚写进回忆的那条，一起换掉——
           否则记忆里留下的是模板句，聊起来还是那句干巴巴的话。
        """
        if not rewritten:
            return 0
        by_key: Dict[tuple, str] = {}
        for ev in rewritten:
            old = getattr(ev, "meta", {}).get("old_text", "") if isinstance(getattr(ev, "meta", None), dict) else ""
            new = str(getattr(ev, "text", "") or "")
            if new and old and new != old:
                by_key[(str(getattr(ev, "at", "")), old)] = new

        if not by_key:
            return 0
        changed = 0
        result = self.last_tick_result
        for ev in list(getattr(result, "events", []) or []) if result else []:
            key = (str(getattr(ev, "at", "")), str(getattr(ev, "text", "")))
            if key in by_key:
                ev.text = by_key[key]
                changed += 1
        for entry in list(getattr(self.state, "memory", []) or []):
            key = (str(getattr(entry, "at", "")), str(getattr(entry, "text", "")))
            if key in by_key:
                entry.text = by_key[key]
                changed += 1
        return changed

    def _apply_rewrites(self, keys: List[tuple], texts: List[str]) -> int:
        """按 (时刻, 旧文本) 把新文本回填到事件对象与回忆上。

        自由时间的事在 flush 里才写出来，那时事件早已落进 recent/记忆，
        所以两边都要换——否则她记得的还是那句模板话。
        """
        pending: Dict[tuple, str] = {}
        for key, text in zip(list(keys or []), list(texts or [])):
            new = str(text or "").strip()
            if not new or len(key) < 2 or new == str(key[1]):
                continue
            pending[(str(key[0]), str(key[1]))] = new
        if not pending:
            return 0
        changed = 0
        result = self.last_tick_result
        for ev in list(getattr(result, "events", []) or []) if result else []:
            k = (str(getattr(ev, "at", "")), str(getattr(ev, "text", "")))
            if k in pending:
                ev.text = pending[k]
                changed += 1
        for entry in list(getattr(self.state, "memory", []) or []):
            k = (str(getattr(entry, "at", "")), str(getattr(entry, "text", "")))
            if k in pending:
                entry.text = pending[k]
                changed += 1
        return changed

    @staticmethod
    async def _call_llm(generate: Any, prompt: str, task_name: str) -> str:
        """调宿主给的模型通道：同步/异步都接受；两参签名不支持就退回单参。"""
        import inspect

        try:
            result = generate(prompt, task_name)
        except TypeError:
            result = generate(prompt)
        if inspect.isawaitable(result):
            return await result
        return result

    async def ensure_bedtime(self, now: Optional[datetime] = None,
                             generate: Any = None) -> Dict[str, Any]:
        """今晚几点睡：每晚问一次模型，问不到就用引擎给的默认值（绝不阻塞推进）。

        「睡觉时间」原来是写死在时段表里的常量，等于每天 23:30 强行闭眼。
        这里让它变成她的决定：模型回一个钟点，解析成功就改今天的下旬；
        回得乱七八糟、超时、没额度，就保留默认值并把今天标记为「定过了」，
        不会每轮都去敲一次模型。
        """
        moment = (now or datetime.now()).replace(microsecond=0)
        day = moment.date()
        if generate is None:
            return {"skipped": "no_llm"}
        try:
            if not rhythm_mod.needs_decision(self.state, day, moment, self.cfg):
                return {"skipped": "not_yet"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
        task_name = "utils"
        try:
            task_name = self.cfg.llm.task_for("polish")
        except Exception:  # noqa: BLE001
            pass
        try:
            prompt = rhythm_mod.prompt(self.state, day, moment, self.cfg)
            raw = await self._call_llm(generate, prompt, task_name)
            minute = rhythm_mod.parse_hhmm(raw)
            if minute is None:
                rhythm_mod.record(self.state, day, decided=True, source="auto")
                return {"ok": False, "reason": "unparsed", "raw": str(raw or "")[:40]}
            rec = rhythm_mod.set_bedtime(self.state, day, minute, source="llm", cfg=self.cfg)
            return {"ok": True, "bedtime": rhythm_mod.fmt(int(rec["bedtime"])),
                    "raw": str(raw or "").strip()[:40]}
        except Exception as exc:  # noqa: BLE001 - 问不到就按默认作息走
            try:
                rhythm_mod.record(self.state, day, decided=True, source="auto")
            except Exception:  # noqa: BLE001
                pass
            return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}

    def snapshot(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        """WebUI 用的整份只读视图。引擎给主体，这里补「她会想起什么」。"""
        moment = now or datetime.now()
        data = self.engine.snapshot(moment)
        self._wake_overlay(data, moment)
        try:
            recall = memory_mod.pick_recall(
                self.state,
                rng_mod.rng_for(self.seed, "recall", getattr(self, "_recall_seq", 0)),
                float(self.state.needs.mood),
            )
            if recall is not None:
                data["recall"] = {"id": recall.id, "text": memory_mod.recall_line(recall)}
            else:
                data["recall"] = None
        except Exception as exc:  # noqa: BLE001
            data.setdefault("recall", None)
            data.setdefault("warnings", []).append(f"recall: {type(exc).__name__}: {exc}")

        # 班级社会 / 人格演化 / 丰富模式状态：模块没到就给空态，前端照样能画
        if klass_mod is not None:
            try:
                data["klass"] = klass_mod.snapshot(self.state)
            except Exception as exc:  # noqa: BLE001
                data.setdefault("warnings", []).append(f"klass: {type(exc).__name__}: {exc}")
        if evolution_mod is not None:
            try:
                data["evolution"] = evolution_mod.snapshot(self.state)
            except Exception as exc:  # noqa: BLE001
                data.setdefault("warnings", []).append(f"evolution: {type(exc).__name__}: {exc}")
        try:
            data["rich"] = {
                "enabled": bool(getattr(self.cfg.llm, "rich_mode", False)),
                "narrative_task": str(self.cfg.llm.task_for("narrative"))
                if hasattr(self.cfg.llm, "task_for") else "planner",
            }
        except Exception:  # noqa: BLE001
            data.setdefault("rich", {"enabled": False})
        return data

    # ---------------------------------------------------------------- 干预

    def nudge_mood(self, stress_delta: float = 0.0, valence: float = 0.0) -> None:
        """WebUI 干预用：把一次情绪变化同时记进本地状态与写回队列。"""
        if stress_delta:
            self.state.needs.stress = max(0.0, min(1.0, self.state.needs.stress + stress_delta))
        if valence:
            self.state.needs.mood = max(0.0, min(1.0, self.state.needs.mood + valence))
        self.hooks.writeback_queue.append({
            "kind": "mood",
            "stress_delta": round(stress_delta * 20.0, 2),
            "valence": round(valence * 100.0, 2),
            "reason": "学生日程干预",
        })


__all__ = ["SimWorld", "WorldHooks"]
