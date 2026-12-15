# -*- coding: utf-8 -*-
"""WebUI 的数据与操作接口（mix-in 到插件类）。

契约来自 docs/recon/01-webui-contract.md，这里的每一条都是硬约束：

- 方法用 @API("对外名", description=..., version="1") 暴露；宿主用 dir(instance) 扫属性，
  把「属性名」当 handler_name、把 @API 的名字当对外 API 名。
- **形参名必须与 webui.json 里 parameters 的键一字不差**（多一个少一个都是 422）。
- 返回 JSON 可序列化值本身（不是 HTML、不是 Response），宿主原样塞进 result。
- 单次调用超时 10 秒、同插件并发 2 —— 所以这里只做「读快照 + 改几个慢变量」，
  耗时的身体读写（world.flush 的 RPC）丢到后台任务里，绝不挡在返回路径上。
- 假定宿主实例上已有 self.world（SimWorld）与 self.config；都用 getattr 兜底，
  world 不在时返回 {"error": "世界还没初始化"}，不抛异常（抛出去只会变成宿主 502 + 日志里一行）。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

try:  # 宿主按包加载
    from maibot_sdk import API
except Exception:  # pragma: no cover - 单测 / 静态检查时没有 SDK：退化成只挂名字的装饰器
    def API(name: str, description: str = "", version: str = "1", **kwargs: Any):
        def decorator(func):
            setattr(func, "__api_name__", name)
            return func

        return decorator

try:  # 宿主按包加载：<plugin>.interfaces.webui
    from ..core import calendar as calendar_mod
    from ..core import clock, intent as intent_mod, rhythm, timetable
    from ..core.models import DIFFICULTY_LABEL, MemoryEntry
    from ..sim import game_flavor
    from ..sim import relations as relations_mod
except ImportError:  # pragma: no cover - 以插件目录为根导入
    from core import calendar as calendar_mod
    from core import clock, intent as intent_mod, rhythm, timetable
    from core.models import DIFFICULTY_LABEL, MemoryEntry
    from sim import game_flavor
    from sim import relations as relations_mod

log = logging.getLogger(__name__)

#: 归一化到 0..1 的慢变量（money 单独处理，单位是元）
_NEED_KEYS = ("sleep_debt", "fatigue", "hunger", "stress", "mood", "health", "focus")

#: 干预动作：前端只传 kind，代价与效果都写在后端（前端负责把 cost 显示出来）
_INTERVENTIONS: Dict[str, Dict[str, Any]] = {
    "ask_leave": {
        "label": "请假一天",
        "cost": "不涨违纪，但那天落下的课对月考有影响",
        "needs": {"mood": 0.10, "stress": -0.15, "sleep_debt": -0.08},
        "rules": {"absent": 1},
        "kind": "制度",
        "text": "今天请了假没去学校，家里安静得有点不习惯",
        "valence": 0.15,
    },
    "grind_night": {
        "label": "今晚熬夜刷题",
        "cost": "会更累，第二天早上容易迟到",
        "needs": {"sleep_debt": 0.18, "fatigue": 0.12, "focus": -0.08, "stress": 0.04},
        "rules": {},
        "kind": "学业",
        "text": "台灯开到很晚，练习册翻到最后一页也没合上",
        "valence": 0.05,
    },
    "skip_study": {
        "label": "翘掉晚自习",
        "cost": "可能记一次违纪，不过心情会好一些",
        "needs": {"mood": 0.12, "stress": -0.10},
        "rules": {"violation": 1},
        "kind": "制度",
        "text": "晚自习没去，在操场边坐了一会儿，风比教室里的空气好",
        "valence": 0.20,
    },
    "eat_expensive": {
        "label": "去食堂点个贵的",
        "cost": "花点钱，吃饱了心情也会好一点",
        "needs": {"hunger": -0.30, "mood": 0.08},
        "rules": {},
        "money": -28.0,
        "kind": "生活",
        "text": "在食堂点了份贵的，吃完觉得这钱花得值",
        "valence": 0.18,
    },
}

#: 该补进 memory 的 reconcile 结果（其余都是「没发生」的托辞，不落回忆）
_RECONCILE_KEEP = (None, "", "failed")


# ---------------------------------------------------------------- 小工具

def _clamp01(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:  # NaN
        return default
    return max(0.0, min(1.0, num))


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_date(text: Any) -> Optional[date]:
    try:
        return datetime.strptime(str(text)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _prev_semester_start(start: date) -> date:
    """上一个学期的第一个周一（calendar 只有 next_semester_start，这里反着走一步）。"""
    if start.month >= 9:
        return calendar_mod.spring_start(start.year)
    return calendar_mod.autumn_start(start.year - 1)


def _term_label_of(day: date, current_start: Optional[date], current_term: int) -> str:
    """把某一天换算成「高一上」这类学期标签；算不出来返回空串。"""
    if current_start is None:
        return ""
    try:
        semester = calendar_mod.semester_start_for(day)
    except (TypeError, ValueError):
        return ""
    steps = 0
    cursor = current_start
    while semester < cursor and steps < 12:
        cursor = _prev_semester_start(cursor)
        steps += 1
    return calendar_mod.semester_label(max(1, current_term - steps))


def _state_of(world: Any) -> Any:
    return getattr(world, "state", None)


def _difficulty_of(state: Any) -> str:
    return clock.normalize_difficulty(getattr(getattr(state, "meta", None), "difficulty", "normal"))


def _semester_start_of(state: Any) -> Optional[date]:
    start = _parse_date(getattr(getattr(state, "career", None), "semester_start", ""))
    return start or calendar_mod.semester_start_for(date.today())


# ---------------------------------------------------------------- 快照整形

def _normalize_snapshot(snap: Dict[str, Any]) -> Dict[str, Any]:
    """补齐顶层键的类型，保证前端拿到的东西永远是「好用」的形状。"""
    for key in ("exams", "people", "memories", "tags", "actions"):
        if not isinstance(snap.get(key), list):
            snap[key] = []
    for key in ("meta", "now", "needs", "today", "week", "rules", "llm"):
        if not isinstance(snap.get(key), dict):
            snap[key] = {}
    if not isinstance(snap["today"].get("events"), list):
        snap["today"]["events"] = []
    if not isinstance(snap["today"].get("timeline"), list):
        snap["today"]["timeline"] = []
    if not isinstance(snap["today"].get("meals"), list):
        snap["today"]["meals"] = []
    if not isinstance(snap["week"].get("days"), list):
        snap["week"]["days"] = []
    if not isinstance(snap["week"].get("exam_days"), list):
        snap["week"]["exam_days"] = []
    if "recall" not in snap:
        snap["recall"] = None
    return snap


# ---------------------------------------------------------------- 逐时段日程

#: 「课 / 自习」性质的时段：用来圈定当天的在校窗口
_SCHOOL_KINDS = ("class", "study")

#: 非正课时段「干什么」的兜底说法（正课直接用科目名）
_WHAT_BY_KIND: Dict[str, str] = {
    "class": "上课",
    "study": "自习",
    "break": "课间休息",
    "meal": "吃饭",
    "rest": "休息",
    "free": "自由活动",
    "sleep": "睡觉",
}

#: 时段名里带了具体活儿，就别用 kind 的泛称（大课间·跑操 不是「课间休息」）
_NAME_ACTIVITY: tuple = (
    ("扫除", "扫除"),
    ("值日", "扫除"),
    ("跑操", "跑操"),
    ("出操", "跑操"),
    ("体操", "做操"),
    ("卧谈", "聊天"),
)


def _activity_of(name: str, kind: str) -> str:
    """「干什么」这一列：优先时段名里的具体活儿，其次按 kind 泛称。"""
    for key, word in _NAME_ACTIVITY:
        if key in name:
            return word
    return _WHAT_BY_KIND.get(kind, "活动")


def _minutes_of(value: Any) -> Optional[int]:
    """'07:40' / '7:40' / '24:00' -> 当天分钟数；认不出来回 None。"""
    parts = str(value or "").strip().split(":")
    if len(parts) < 2:
        return None
    try:
        return int(parts[0]) * 60 + int(parts[1] or 0)
    except ValueError:
        return None


def _schedule_rows(snap: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把 today.timeline（24 小时平铺）收成「这一天的日程列表」。

    前端要的是逐行的「时间区间 / 节次名 / 干什么 / 状态」，而 timeline 是给 24 小时
    色带用的、含睡眠与深夜段，所以这里做两件事：

    1. 圈窗口：第一段正课/自习 → 最后一段正课/自习的下一段。教学日就是
       「早读 07:40」到「放学后/值日」，夜里那几段不进列表；周末没有正课时
       退回「整段非睡眠时段」，保证哪天都有东西看。
    2. 定状态：done / now / todo 直接取 timeline 的 done/current（引擎按分钟算过），
       当前段的剩余分钟取 now.left_minutes —— 前端不再自己算一遍。

    不覆盖数据契约：结果只放在 snap["ui"] 下，engine.snapshot() 的形状不变。
    """
    today = snap.get("today") or {}
    timeline = [row for row in (today.get("timeline") or []) if isinstance(row, dict)]
    if not timeline:
        return []
    now = snap.get("now") or {}
    school = [i for i, row in enumerate(timeline) if str(row.get("kind") or "") in _SCHOOL_KINDS]
    if school:
        first = school[0]
        stop = min(len(timeline) - 1, school[-1] + 1)     # +1：把值日/放学后那一段也带上
    else:
        first, stop = 0, len(timeline) - 1

    rows: List[Dict[str, Any]] = []
    for index, row in enumerate(timeline):
        if index < first or index > stop:
            continue
        kind = str(row.get("kind") or "")
        if kind == "sleep":
            continue
        status = "now" if row.get("current") else ("done" if row.get("done") else "todo")
        start_min = _minutes_of(row.get("start"))
        end_min = _minutes_of(row.get("end"))
        minutes = (end_min - start_min) if (start_min is not None and end_min is not None) else 0
        subject = str(row.get("subject") or "") or None
        rows.append({
            "id": str(row.get("id") or ""),
            "name": str(row.get("name") or ""),
            "start": str(row.get("start") or ""),
            "end": str(row.get("end") or ""),
            "kind": kind,
            "subject": subject,
            "what": subject or _activity_of(str(row.get("name") or ""), kind),
            "status": status,
            "left_min": _as_int(now.get("left_minutes"), 0) if status == "now" else 0,
            "minutes": int(max(0, minutes)),
            "compact": bool(0 < minutes <= 10),
        })
    return rows


def _schedule_span(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """列表覆盖的时间范围与进度（前端表头那一行用）。"""
    if not rows:
        return {}
    return {
        "start": rows[0]["start"],
        "end": rows[-1]["end"],
        "count": len(rows),
        "done": sum(1 for row in rows if row.get("status") == "done"),
        "current": next((row["id"] for row in rows if row.get("status") == "now"), ""),
    }


def _ui_extra(world: Any, snap: Dict[str, Any]) -> Dict[str, Any]:
    """数据契约之外的「呈现辅助」：不覆盖契约字段，只放在 snap["ui"] 下。

    - memory_terms：memory.at 的日期 -> 「高一上」这类学期标签（前端按学期分段）
    - event_body：事件行的 (at, text) -> 当时的身体读数（memory.body，事件本身不带 body）
    - schedule / schedule_span：今天的逐时段日程（在校窗口 + 状态 + 剩余分钟），「此刻」卡的纵向列表用
    - errors：引擎钩子记下的异常（world.hooks.errors 会在 flush 时被清空，这里只读不写）
    """
    state = _state_of(world)
    meta = snap.get("meta") or {}
    career = getattr(state, "career", None)
    semester_start = _semester_start_of(state) if state is not None else None
    term = _as_int(meta.get("term"), 1) or 1

    # 快照里的 week.days 只有 weekday/label/slots，没有日期（engine 那边不需要）。
    # 课表要标考试日、要高亮今天，就得有日期 —— 在这里补，语义与 week 查询完全一致。
    week = snap.get("week") or {}
    week_days = week.get("days") if isinstance(week.get("days"), list) else []
    current_week = _as_int(meta.get("week_no"), 1) or 1
    if semester_start and week_days:
        week_no = _as_int(week.get("week_no"), current_week) or current_week
        begin = semester_start + timedelta(days=(max(1, week_no) - 1) * 7)
        for row in week_days:
            if isinstance(row, dict) and not row.get("date"):
                row["date"] = (begin + timedelta(days=_as_int(row.get("weekday"), 0))).isoformat()

    memory_terms: Dict[str, str] = {}
    for row in snap.get("memories") or []:
        stamp = str((row or {}).get("at") or "")
        day = _parse_date(stamp)
        if day is None:
            continue
        memory_terms[day.isoformat()] = _term_label_of(day, semester_start, term)

    event_body: Dict[str, Dict[str, Any]] = {}
    by_key: Dict[Any, Any] = {}
    for row in snap.get("memories") or []:
        row = row or {}
        body = row.get("body")
        if isinstance(body, dict) and body:
            by_key[(str(row.get("at") or ""), str(row.get("text") or ""))] = body
    for row in (snap.get("today") or {}).get("events") or []:
        row = row or {}
        key = (str(row.get("at") or ""), str(row.get("text") or ""))
        body = by_key.get(key)
        if body:
            event_body["%s|%s" % key] = body

    errors: List[str] = []
    hooks = getattr(world, "hooks", None)
    for item in list(getattr(hooks, "errors", []) or [])[:6]:
        errors.append(str(item))

    schedule = _schedule_rows(snap)

    # 念头账：正在过的那件事、今天的念头、偏好与平衡、她刚想跟你说的话
    intent: Dict[str, Any] = {}
    notebook: Dict[str, Any] = {}
    family: Dict[str, Any] = {}
    today_text = str((snap.get("now") or {}).get("at") or "")[:10] or datetime.now().date().isoformat()
    if state is not None:
        try:
            intent = intent_mod.view(state, today_text)
        except Exception as exc:  # noqa: BLE001 - 念头账读不到不该让整页打不开
            log.debug("念头账读取失败：%s", exc)
            intent = {}
        try:
            notebook = game_flavor.view(state, today_text)
            family = game_flavor.family_view(state)
        except Exception as exc:  # noqa: BLE001 - 手记视图读不到也不该让整页打不开
            log.debug("游戏手记读取失败：%s", exc)
            notebook = {}
            family = {}

    difficulty = _difficulty_of(state) if state is not None else "normal"
    # 她什么时候开口：WebUI 那张便签要显示「今天第几次 / 上限」
    voice: Dict[str, Any] = {}
    try:
        voice_cfg = getattr(getattr(world, "cfg", None), "voice", None)
        if voice_cfg is not None:
            voice = {
                "daily_limit": _as_int(getattr(voice_cfg, "daily_limit", 6), 6),
                "threshold": round(_clamp01(getattr(voice_cfg, "share_threshold", 0.55), 0.55), 2),
                "min_gap_minutes": _as_int(getattr(voice_cfg, "min_gap_minutes", 45), 45),
                "auto_stream": bool(getattr(voice_cfg, "auto_stream", True)),
            }
    except Exception:  # noqa: BLE001 - 读不到就按默认显示
        voice = {}

    # 在吃的药（外部医嘱）：页签上亮一下，方便确认联动真的在走
    medication: Dict[str, Any] = {}
    evo = getattr(state, "evolution", None) if state is not None else None
    med = evo.get("medication") if isinstance(evo, dict) else None
    if isinstance(med, dict) and med.get("drug"):
        medication = {"drug": str(med["drug"]), "times": _as_int(med.get("times"), 0)}
    return {
        "semester_label": calendar_mod.semester_label(term),
        "difficulty": difficulty,
        "difficulty_label": DIFFICULTY_LABEL.get(difficulty, difficulty),
        "total_weeks": _as_int(getattr(career, "total_weeks", 20), 20) or 20,
        "current_week": _as_int(meta.get("week_no"), 1) or 1,
        "semester_start": semester_start.isoformat() if semester_start else "",
        "memory_terms": memory_terms,
        "event_body": event_body,
        "schedule": schedule,
        "schedule_span": _schedule_span(schedule),
        "intent": intent,
        "notebook": notebook,
        "family": family,
        "voice": voice,
        "medication": medication,
        "errors": errors,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _week_payload(world: Any, week_no: int) -> Dict[str, Any]:
    """任意周次的课表网格（与 engine.snapshot().week 同形，另加 date / total_weeks）。

    为什么在接口层重算而不去戳 engine 的私有方法：timetable.build_week 是纯函数，
    (seed, 难度档, 周次) 一致就得到同一张表，所以这里的结果与 snapshot 里那一周逐格相同，
    同时能提前看到未来周（设计文档「可看下周」）。
    """
    state = _state_of(world)
    difficulty = _difficulty_of(state)
    seed = _as_int(getattr(world, "seed", 0), 0)
    if not seed:
        seed = _as_int(getattr(getattr(state, "meta", None), "seed", 0), 0)
    career = getattr(state, "career", None)
    total_weeks = _as_int(getattr(career, "total_weeks", 20), 20) or 20
    week_no = max(1, min(total_weeks, _as_int(week_no, 1) or 1))

    table = timetable.build_week(seed, difficulty, week_no)
    start = _semester_start_of(state)
    begin = (start + timedelta(days=(week_no - 1) * 7)) if start else None

    # 周末两天照样进表：没有课，但「在家的一天」也是她的作息，
    # 只画周一到周五会让人以为周末不存在。
    days_count = 7
    days: List[Dict[str, Any]] = []
    for weekday in range(days_count):
        plan = clock.day_kind(difficulty, weekday)
        cfg = getattr(world, "cfg", None)
        bounds: Dict[str, Any] = {}
        if begin is not None:
            try:
                bounds = rhythm.bounds(state, begin + timedelta(days=weekday), cfg)
            except Exception:  # noqa: BLE001 - 作息取不到就用默认表，别让课表打不开
                bounds = {}
        slots = clock.slots_for_kind(plan, difficulty, **bounds)
        subjects = timetable.subjects_of(table, weekday)
        days.append({
            "weekday": weekday,
            "label": timetable.WEEKDAY_LABEL[weekday],
            "date": (begin + timedelta(days=weekday)).isoformat() if begin else "",
            "plan": plan,
            "home": bool(clock.is_home_plan(plan)),
            "subjects": subjects,
            "slots": [
                {
                    "name": slot.name,
                    "start": slot.start,
                    "end": slot.end,
                    "kind": slot.kind,
                    "subject": subjects[slot.period - 1]
                    if slot.period and slot.period <= len(subjects) else None,
                }
                for slot in slots
            ],
        })

    current_week = _as_int(getattr(career, "week_no", 1), 1) or 1
    return {
        "week_no": week_no,
        "total_weeks": total_weeks,
        "difficulty": difficulty,
        "days_count": days_count,
        "is_current": week_no == current_week,
        "days": days,
        "exam_days": calendar_mod.exam_days_in_week(state, week_no),
    }


# ---------------------------------------------------------------- 接口本体

class WebUI:
    """靠多重继承混入插件类：宿主按 @API 名注册成可调用接口。"""

    # ---- 内部：拿 world / 造快照（任何一步失败都变成 {"error": ...}）

    def _world(self) -> Any:
        world = getattr(self, "world", None)
        if world is None or not hasattr(world, "snapshot"):
            return None
        return world

    def _payload(self) -> Dict[str, Any]:
        world = self._world()
        if world is None:
            return {"error": "世界还没初始化"}
        try:
            snap = world.snapshot()
        except Exception as exc:  # noqa: BLE001 - 快照失败也要给前端一个能显示的东西
            log.warning("WebUI 快照失败：%s: %s", type(exc).__name__, exc)
            return {"error": "快照生成失败：%s" % exc}
        if not isinstance(snap, dict):
            return {"error": "世界返回的快照不是字典：%s" % type(snap).__name__}
        snap = _normalize_snapshot(snap)
        try:
            snap["ui"] = _ui_extra(world, snap)
        except Exception as exc:  # noqa: BLE001 - 呈现辅助不能拖垮主数据
            log.warning("WebUI 呈现辅助失败：%s: %s", type(exc).__name__, exc)
            snap["ui"] = {"errors": ["呈现辅助失败：%s" % exc]}
        return snap

    def _kick_flush(self) -> None:
        """身体读写放后台：RPC 可能几十毫秒到几秒，不能堵在 10 秒的接口预算里。"""
        world = self._world()
        flush = getattr(world, "flush", None)
        if not callable(flush):
            return
        running = getattr(self, "_webui_flush_task", None)
        if running is not None and not getattr(running, "done", lambda: True)():
            return  # 上一轮还没写完，不排队堆积

        async def _run() -> None:
            try:
                await flush()
            except Exception as exc:  # noqa: BLE001 - 写身体失败只记日志
                log.warning("WebUI 后台 flush 失败：%s: %s", type(exc).__name__, exc)

        try:
            self._webui_flush_task = asyncio.create_task(_run())
        except RuntimeError:  # 没有事件循环（同步调用 / 单测）就放弃这次写回
            log.debug("WebUI flush 未调度：没有事件循环")

    @staticmethod
    def _tick_view(result: Any) -> Dict[str, Any]:
        view: Dict[str, Any] = {"notes": [], "events": 0, "memories": 0}
        if result is None:
            return view
        notes = getattr(result, "notes", None)
        if isinstance(notes, (list, tuple)):
            view["notes"] = [str(n) for n in notes][:8]
        events = getattr(result, "events", None)
        if isinstance(events, (list, tuple)):
            view["events"] = len(events)
        memories = getattr(result, "memories", None)
        if isinstance(memories, (list, tuple)):
            view["memories"] = len(memories)
        return view

    # ---- 读

    @API("ui_snapshot", description="整份只读视图（world.snapshot()）")
    async def ui_snapshot(self) -> dict:
        return self._payload()

    @API("ui_week", description="指定周次的课表网格")
    async def ui_week(self, week_no: int = 1) -> dict:
        world = self._world()
        if world is None:
            return {"error": "世界还没初始化"}
        try:
            return _week_payload(world, week_no)
        except Exception as exc:  # noqa: BLE001
            log.warning("WebUI 取周次课表失败：%s: %s", type(exc).__name__, exc)
            return {"error": "取第 %s 周课表失败：%s" % (week_no, exc)}

    # ---- 写

    @API("ui_refresh", description="推进到今天（或只结算当前时段）并返回快照")
    async def ui_refresh(self, mode: str = "tick") -> dict:
        world = self._world()
        if world is None:
            return {"error": "世界还没初始化"}
        mode = str(mode or "tick").strip().lower()
        if mode not in ("tick", "settle"):
            mode = "tick"
        try:
            result = world.settle_now() if mode == "settle" else world.tick()
        except Exception as exc:  # noqa: BLE001
            log.warning("WebUI 推进失败：%s: %s", type(exc).__name__, exc)
            return {"error": "推进失败：%s" % exc, "mode": mode}
        self._kick_flush()
        out = self._tick_view(result)
        out.update({"ok": True, "mode": mode, "snapshot": self._payload()})
        return out

    @API("ui_reset", description="重开一局：旧存档进 archive/，用新种子重建世界")
    async def ui_reset(self, seed: int = 0) -> dict:
        """重建世界。名字、学号、宿管有无、兴趣起点都重新摇一遍。"""
        maker = getattr(self, "reset_world", None)
        if not callable(maker):
            return {"error": "这个版本没有重建能力"}
        try:
            out = await maker(int(seed or 0))
        except Exception as exc:  # noqa: BLE001
            log.warning("重建世界失败：%s: %s", type(exc).__name__, exc)
            return {"error": "重建失败：%s" % exc}
        if out.get("ok"):
            out["snapshot"] = self._payload()
        return out

    @API("ui_intervene", description="干预动作：请假 / 熬夜刷题 / 翘晚自习 / 食堂点贵的")
    async def ui_intervene(self, kind: str = "") -> dict:
        world = self._world()
        if world is None:
            return {"error": "世界还没初始化"}
        key = str(kind or "").strip()
        spec = _INTERVENTIONS.get(key)
        if spec is None:
            return {"ok": False, "error": "未知的干预动作：%s" % key,
                    "allowed": sorted(_INTERVENTIONS.keys())}
        state = _state_of(world)
        if state is None:
            return {"error": "世界还没初始化"}

        needs = getattr(state, "needs", None)
        applied: Dict[str, float] = {}
        for field, delta in (spec.get("needs") or {}).items():
            if needs is None or field not in _NEED_KEYS:
                continue
            before = _clamp01(getattr(needs, field, 0.0))
            after = _clamp01(before + float(delta))
            setattr(needs, field, after)
            applied[field] = round(after - before, 4)
        money_delta = float(spec.get("money") or 0.0)
        if needs is not None and money_delta:
            before_money = max(0.0, float(getattr(needs, "money", 0.0) or 0.0))
            after_money = max(0.0, before_money + money_delta)
            needs.money = after_money
            applied["money"] = round(after_money - before_money, 2)

        rules = getattr(state, "rules", None)
        rules_hit: Dict[str, int] = {}
        for field, step in (spec.get("rules") or {}).items():
            if rules is None:
                continue
            attr = "teacher_talks" if field == "talk" else "%s_count" % field
            if not hasattr(rules, attr):
                continue
            setattr(rules, attr, _as_int(getattr(rules, attr, 0), 0) + int(step))
            rules_hit[attr] = _as_int(getattr(rules, attr, 0), 0)

        entry = None
        try:
            now = datetime.now()
            entry = MemoryEntry(
                id="ui-%s-%s" % (key, now.strftime("%Y%m%d%H%M%S")),
                at=now.strftime("%Y-%m-%dT%H:%M:%S"),
                slot="intervene",
                kind=str(spec.get("kind") or "生活"),
                valence=float(spec.get("valence") or 0.0),
                text=str(spec.get("text") or ""),
                tags=["干预", key],
                actors=[],
                body=needs.to_dict() if hasattr(needs, "to_dict") else {},
            )
            state.add_memory(entry)
        except Exception as exc:  # noqa: BLE001 - 记忆写失败不影响干预本身
            log.warning("WebUI 干预记忆写入失败：%s: %s", type(exc).__name__, exc)
            entry = None

        # 身体联动：把这次情绪变化也排进写回队列（bridge 不在时只是排队，不报错）
        nudge = getattr(world, "nudge_mood", None)
        if callable(nudge):
            try:
                nudge(
                    stress_delta=float(applied.get("stress") or 0.0),
                    valence=float(spec.get("valence") or 0.0),
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("WebUI nudge_mood 失败：%s: %s", type(exc).__name__, exc)
        self._kick_flush()

        return {
            "ok": True,
            "kind": key,
            "label": str(spec.get("label") or key),
            "cost": str(spec.get("cost") or ""),
            "applied": applied,
            "rules": rules_hit,
            "memory": entry.to_dict() if entry is not None else None,
            "snapshot": self._payload(),
        }

    @API("ui_reconcile", description="去说句话：走和解判定（有成功概率，失败会更糟）")
    async def ui_reconcile(self, npc_id: str = "") -> dict:
        world = self._world()
        if world is None:
            return {"error": "世界还没初始化"}
        state = _state_of(world)
        if state is None:
            return {"error": "世界还没初始化"}
        target = str(npc_id or "").strip()
        if not target:
            return {"ok": False, "error": "没指定要跟谁说话"}
        try:
            event = relations_mod.reconcile(state, target)
        except Exception as exc:  # noqa: BLE001
            log.warning("WebUI 和解判定失败：%s: %s", type(exc).__name__, exc)
            return {"ok": False, "error": "和解判定失败：%s" % exc}

        meta = dict(getattr(event, "meta", None) or {})
        blocked = meta.get("blocked")
        payload: Dict[str, Any] = {
            "ok": True,
            "npc_id": target,
            "text": str(getattr(event, "text", "") or ""),
            "valence": round(float(getattr(event, "valence", 0.0) or 0.0), 3),
            "blocked": "" if blocked in _RECONCILE_KEEP else str(blocked),
            "conflict_level": _as_int(meta.get("conflict_level"), 0),
            "prob": meta.get("prob"),
            "snapshot": None,
        }
        if blocked not in _RECONCILE_KEEP:
            # 没发生的事（不认识的人 / 本来没闹僵 / 冷却中 / 已经摊牌）：只回一句话，不落库
            payload["snapshot"] = self._payload()
            return payload

        # 真的发生了一件事：进最近事件流，也进回忆（「试过但没成」同样值得记住）
        try:
            row = event.to_dict() if hasattr(event, "to_dict") else {}
            if isinstance(row, dict):
                row["meta"] = meta
                state.push_recent(row)
            now = datetime.now()
            stamp = str(getattr(event, "at", "") or "") or now.strftime("%Y-%m-%dT%H:%M:%S")
            memory = MemoryEntry(
                id="ui-reconcile-%s-%s" % (target, now.strftime("%Y%m%d%H%M%S")),
                at=stamp[:19],
                slot="reconcile",
                kind="人际",
                valence=float(getattr(event, "valence", 0.0) or 0.0),
                text=str(getattr(event, "text", "") or ""),
                tags=["人际", "和解", "干预"],
                actors=[],
                body=state.needs.to_dict() if hasattr(state.needs, "to_dict") else {},
            )
            state.add_memory(memory)
        except Exception as exc:  # noqa: BLE001
            log.warning("WebUI 和解落地失败：%s: %s", type(exc).__name__, exc)

        self._kick_flush()
        payload["snapshot"] = self._payload()
        return payload

    # ------------------------------------------------------------ 外部指挥：吃药日程
    #
    # 治疗的指挥权在「麦麦身体」：吃什么药、吃多久、什么时候停，都由它通过
    # 这里的 set_medication 下达。学生侧只负责两件事：
    #   1. 把「到点吃药」排进日常（挂在三餐后，sim/physiology._meal 执行）；
    #   2. 每吃一剂向身体回报一次（log_medication），药物效果由身体自己算。
    # 学生侧不做任何疗效/疗程判断——判断错了药，比没有药更糟。

    @API("set_medication", description="设置或清除吃药日程（供麦麦身体等外部插件下达医嘱）", version="1", public=True)
    async def set_medication(self, plan: Optional[Dict[str, Any]] = None) -> dict:
        """下达/撤销医嘱。

        plan 形态（除 drug 外都可省）：
          {"drug": "退烧药",        # 药名（她嘴里说的名字，照原样传递）
           "anchor": "meal",        # 挂在哪个例行时段上，目前只认 meal（一日三餐后）
           "until": "2026-12-20",   # 可选：吃到哪天为止（含当天），到点自动停
           ...其余标量字段原样保留，身体自己要读的照带}

        清除：传 {"clear": true}，或不带 drug 的 plan。
        """
        world = self._world()
        if world is None:
            return {"error": "世界还没初始化"}
        state = _state_of(world)
        if state is None:
            return {"error": "世界还没初始化"}
        evo = getattr(state, "evolution", None)
        if not isinstance(evo, dict):
            return {"ok": False, "error": "存档不支持演化账"}

        def _clear() -> dict:
            old = evo.pop("medication", None)
            return {"ok": True, "cleared": isinstance(old, dict)}

        if not isinstance(plan, dict) or not plan or plan.get("clear"):
            return _clear()
        drug = str(plan.get("drug") or "").strip()
        if not drug:
            return _clear()
        anchor = str(plan.get("anchor") or "meal").strip().lower()
        if anchor != "meal":
            return {"ok": False, "error": "anchor 目前只支持 meal（一日三餐后）"}
        until = str(plan.get("until") or "").strip()
        if until:
            try:
                datetime.strptime(until, "%Y-%m-%d")
            except ValueError:
                return {"ok": False, "error": "until 格式应为 YYYY-MM-DD，如 2026-12-20"}

        stored: Dict[str, Any] = {"drug": drug, "anchor": anchor, "times": 0}
        if until:
            stored["until"] = until
        for key, value in plan.items():
            if key not in ("drug", "anchor", "times", "until", "clear") \
                    and isinstance(value, (str, int, float, bool)):
                stored[key] = value
        evo["medication"] = stored
        log.info("收到外部医嘱：%s（until=%s）", drug, until or "未指定")
        return {"ok": True, "plan": dict(stored)}


__all__ = ["WebUI"]
