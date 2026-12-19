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
    from ..core import stages as stages_mod
    from ..core.models import DIFFICULTY_LABEL, MemoryEntry
    from ..sim import game_flavor
    from ..sim import campus_runtime
    from ..sim import relations as relations_mod
except ImportError:  # pragma: no cover - 以插件目录为根导入
    from core import calendar as calendar_mod
    from core import clock, intent as intent_mod, rhythm, timetable
    from core import stages as stages_mod
    from core.models import DIFFICULTY_LABEL, MemoryEntry
    from sim import game_flavor
    from sim import campus_runtime
    from sim import relations as relations_mod

log = logging.getLogger(__name__)

#: 归一化到 0..1 的慢变量（money 单独处理，单位是元）
_NEED_KEYS = ("sleep_debt", "fatigue", "hunger", "stress", "mood", "health", "focus")

#: 用量账本的功能显示名。账本保留原始键，页面只拿展示所需白名单。
_USAGE_LABELS = {"narrative": "校园叙事", "polish": "表达润色", "online": "联网补充", "other": "其他模型调用"}

def _usage_label(feature: Any) -> str:
    key = str(feature or "")
    return _USAGE_LABELS.get(key, key or "其他模型调用")

def _usage_cost_state(row: Dict[str, Any]) -> str:
    calls = int(row.get("calls") or 0)
    known = int(row.get("known_calls") or 0)
    priced = int(row.get("known_cost_calls") or 0)
    unpriced = int(row.get("unpriced_calls") or 0)
    unknown = int(row.get("unknown_usage_calls") or 0)
    if calls > 0 and known == 0:
        return "unknown_usage"
    if priced > 0:
        return "partial_estimated" if unpriced > 0 or known < calls else "estimated"
    return "partial_unknown" if unknown > 0 else "unpriced"

def _usage_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """账本行 → 用量页的白名单字段；未知用量保持 null，不改成 0。"""
    known = bool(row.get("usage_known"))
    estimated = row.get("cost_status") == "estimated" and row.get("estimated_cost") is not None
    if not known:
        cost_state = "unknown_usage"
    else:
        cost_state = "estimated" if estimated else "unpriced"
    return {
        "at": row.get("at_local"),
        "feature": row.get("feature"),
        "label": _usage_label(row.get("feature")),
        "task_name": row.get("task_name") or "",
        "status": row.get("status") or "error",
        "elapsed_ms": row.get("elapsed_ms"),
        "model": row.get("returned_model") or row.get("requested_model") or "",
        "prompt_tokens": row.get("prompt_tokens") if known else None,
        "completion_tokens": row.get("completion_tokens") if known else None,
        "total_tokens": row.get("total_tokens") if known else None,
        "cache_hit_tokens": row.get("cache_hit_tokens") if known else None,
        "cache_state": row.get("cache_state"),
        "estimated_cost_yuan": row.get("estimated_cost") if estimated else None,
        "cost_state": cost_state,
    }

def _usage_totals(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "feature": row.get("feature"), "label": _usage_label(row.get("feature")),
        "calls": row.get("calls", 0), "ok_calls": row.get("ok_calls", 0), "error_calls": row.get("error_calls", 0),
        "known_calls": row.get("known_calls", 0), "unknown_usage_calls": row.get("unknown_usage_calls", 0),
        "input_tokens": row.get("input_tokens", 0), "output_tokens": row.get("output_tokens", 0),
        "total_tokens": row.get("total_tokens", 0), "cached_tokens": row.get("cached_tokens", 0),
        "known_cache_calls": row.get("known_cache_calls", 0),
        "known_cost_calls": row.get("known_cost_calls", 0), "unpriced_calls": row.get("unpriced_calls", 0),
        "cost_micros": row.get("cost_micros"),
        "estimated_cost_yuan": row.get("estimated_cost"),
        "cost_state": _usage_cost_state(row),
    }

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


def _term_label_of(day: date, current_start: Optional[date], current_term: int,
                   stage: str = stages_mod.STAGE_SENIOR) -> str:
    """把某一天换算成「高一上」这类学期标签；算不出来返回空串。"""
    if current_start is None:
        return ""
    stage = stages_mod.normalize_stage(stage)
    try:
        semester = calendar_mod.semester_start_for(day)
    except (TypeError, ValueError):
        return ""
    steps = 0
    cursor = current_start
    # 大学有八个学期；旧高中最多六年，保留原来 12 步的余量。
    limit = max(12, stages_mod.max_grade(stage) * 2 + 2)
    while semester < cursor and steps < limit:
        cursor = _prev_semester_start(cursor)
        steps += 1
    return calendar_mod.semester_label(max(1, current_term - steps), stage)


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

#: 「课 / 自习」性质的时段：用来识别中学的在校时段、给大学课程取科目名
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
    ("熄灯", "熄灯断电后休息"),
    ("断电", "断电休息"),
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


def _stage_of(state: Any = None, snap: Optional[Dict[str, Any]] = None) -> str:
    """日程只认学段，不把大学的课表套进高中模板。"""
    raw: Any = None
    if state is not None:
        try:
            raw = stages_mod.stage_of_state(state)
        except Exception:  # noqa: BLE001 - 合成快照可以只有 meta
            raw = None
    if not raw:
        meta = (snap or {}).get("meta") or {}
        career = getattr(state, "career", None)
        raw = getattr(career, "stage", None) or meta.get("stage") or stages_mod.STAGE_SENIOR
    return stages_mod.normalize_stage(raw)


def _display_profile(state: Any, snap: Dict[str, Any]) -> Dict[str, Any]:
    """学段、年级、专业和校历文案，前后端只读这一份，避免高中字段串到大学。"""
    stage = _stage_of(state, snap)
    meta = snap.get("meta") or {}
    career = getattr(state, "career", None)
    evo = getattr(state, "evolution", None)
    learning = evo.get("student_stage") if isinstance(evo, dict) else None
    if not isinstance(learning, dict):
        learning = {}
    grade = _as_int(getattr(career, "grade", None) or meta.get("grade") or learning.get("grade"), 1) or 1
    grade = max(1, min(stages_mod.max_grade(stage), grade))
    major = ""
    for val in (getattr(career, "major", None), getattr(state, "major", None), meta.get("major"), learning.get("major")):
        if isinstance(val, str) and val.strip():
            major = val.strip()
            break
    if stage == stages_mod.STAGE_COLLEGE and not major:
        try:
            seed = _as_int(getattr(getattr(state, "meta", None), "seed", None) or meta.get("seed"), 0)
            major = stages_mod.major_for(seed, stage, grade)
        except Exception:  # noqa: BLE001 - 展示专业推不出来时保留空值，不拦整页
            major = ""
    if stage != stages_mod.STAGE_COLLEGE:
        major = ""
    term = _as_int(meta.get("term") or getattr(career, "term", 1), 1) or 1
    stage_label = stages_mod.stage_label(stage)
    grade_label = stages_mod.grade_label(stage, grade)
    profile_label = " · ".join(part for part in (stage_label, grade_label, major) if part)
    return {
        "stage": stage,
        "stage_label": stage_label,
        "grade": grade,
        "grade_label": grade_label,
        "major": major,
        "major_label": major,
        "semester_label": calendar_mod.semester_label(term, stage),
        "profile_label": profile_label,
    }


# ---------------------------------------------------------------- 今日生活证据

def _meaningful_records(snap: Dict[str, Any], state: Any = None) -> List[Dict[str, Any]]:
    """只收会说明「她在哪、做了什么」的记录；纯关系寒暄不抢主时间线。"""
    today = snap.get("today") or {}
    day = str((snap.get("now") or {}).get("at") or "")[:10]
    pools: List[Any] = [today.get("events") or []]
    recent = getattr(state, "recent", None) if state is not None else None
    if isinstance(recent, list):
        pools.append(recent)
    merged: Dict[Any, Dict[str, Any]] = {}
    for pool in pools:
        for item in pool:
            if not isinstance(item, dict):
                continue
            at = str(item.get("at") or "")
            if day and at and not at.startswith(day):
                continue
            key = (at, str(item.get("slot") or ""), str(item.get("text") or ""))
            old = merged.get(key)
            if old is None:
                merged[key] = dict(item)
            else:
                for k, v in item.items():
                    if k == "meta" and isinstance(v, dict):
                        if not isinstance(old.get("meta"), dict):
                            old["meta"] = {}
                        old["meta"].update(v)
                    elif k not in old or not old.get(k):
                        old[k] = v
    out: List[Dict[str, Any]] = []
    for event in merged.values():
        meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
        canteen = meta.get("canteen") if isinstance(meta.get("canteen"), dict) else event.get("canteen")
        campus = meta.get("campus") if isinstance(meta.get("campus"), dict) else {}
        narrative = meta.get("narrative") if isinstance(meta.get("narrative"), dict) else {}
        action = meta.get("action") or meta.get("free_time")
        if isinstance(canteen, dict) and canteen:
            out.append(event)
        elif campus or narrative or action:
            out.append(event)
    return out


def _record_priority(event: Dict[str, Any]) -> int:
    meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
    canteen = meta.get("canteen") if isinstance(meta.get("canteen"), dict) else event.get("canteen")
    campus = meta.get("campus") if isinstance(meta.get("campus"), dict) else {}
    if isinstance(canteen, dict) and canteen:
        return 0
    if campus:
        return 1
    if meta.get("narrative"):
        return 2
    return 3


def _event_slot(event: Dict[str, Any]) -> str:
    meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
    campus = meta.get("campus") if isinstance(meta.get("campus"), dict) else {}
    return str(event.get("slot") or campus.get("slot_id") or "")


def _record_for_row(row: Dict[str, Any], records: List[Dict[str, Any]], meals: List[Dict[str, Any]],
                    status: str, now_at: str) -> Optional[Dict[str, Any]]:
    """过去/正在的时段才许挂实际记录；未来待办永远是计划。"""
    if status == "todo":
        return None
    rid = str(row.get("id") or "")
    start_min = _minutes_of(row.get("start"))
    end_min = _minutes_of(row.get("end"))
    for event in sorted(records, key=_record_priority):
        at = str(event.get("at") or "")
        if at and now_at and at > now_at:
            continue
        slot = _event_slot(event)
        if slot and slot != rid:
            continue
        # slot id 每天会复用（昨晚的深夜自由和今晚的叫同一个名字）。
        # 已入账事件还必须落在这行自己的当天时间范围里；否则昨天零点入账的记录，
        # 会穿越成今晚尚未发生的经历。缺时间戳的旧数据才只按 slot 兼容。
        if at and start_min is not None and end_min is not None:
            minute = _minutes_of(at[11:16])
            if minute is not None:
                if not (start_min <= minute <= end_min):
                    continue
                if slot or (start_min < minute <= end_min):
                    return event
        elif slot:
            return event
    if row.get("kind") == "meal":
        for meal in meals:
            if not isinstance(meal, dict) or not meal:
                continue
            when = str(meal.get("when") or "")
            name = str(row.get("name") or "")
            # 旧快照的 today.meals 只有食堂明细，没有 slot id；按餐名/时段 id 回配。
            meal_ids = {"早饭": ("breakfast",), "早餐": ("breakfast",), "午饭": ("lunch", "noon"), "午餐": ("lunch", "noon"), "晚饭": ("dinner",), "晚餐": ("dinner",)}
            if (when and (when == name or when in name or name in when or (when == "早饭" and name == "早餐"))) or rid in meal_ids.get(when, ()):
                return {"_meal_only": True, "meta": {"canteen": dict(meal)}, "text": ""}
    return None


def _planned_place(row: Dict[str, Any], stage: str, has_school: bool, has_evening_study: bool) -> str:
    name = str(row.get("name") or "")
    rid = str(row.get("id") or "")
    kind = str(row.get("kind") or "")
    blob = name + " " + rid
    if "图书馆" in blob:
        return "图书馆"
    if any(word in blob for word in ("熄灯", "断电", "宿舍")) or (stage == stages_mod.STAGE_COLLEGE and kind in ("sleep", "rest") and "家" not in blob):
        return "宿舍"
    if kind == "meal" or any(word in blob for word in ("早餐", "午餐", "晚餐", "吃饭", "食堂")):
        if any(word in blob for word in ("早餐", "早饭", "breakfast")):
            return "食堂" if has_school or stage == stages_mod.STAGE_COLLEGE else "家里或食堂"
        if any(word in blob for word in ("午", "lunch", "noon")):
            return "食堂" if has_school or stage == stages_mod.STAGE_COLLEGE else "家里"
        if any(word in blob for word in ("晚", "dinner")):
            return "食堂" if stage == stages_mod.STAGE_COLLEGE or has_evening_study else "家里或食堂"
        return "食堂" if has_school else "家里或食堂"
    if any(word in blob for word in ("操场", "跑道", "体育场", "锻炼", "运动", "跑操", "做操")):
        return "操场"
    if kind in ("class", "study"):
        return "教室"
    if kind == "break":
        return "校园" if has_school else "家里"
    # 「回家路上」的 id 可能也含 home；先认路程，别把正在回家写成已经在家。
    if any(word in name for word in ("路上", "通勤", "回家", "出门")):
        return "路上"
    if any(word in blob for word in ("卧室", "家里", "到家", "home", "bedroom", "在家")):
        return "家里"
    if any(word in blob for word in ("到校", "入校", "校门", "arrive", "校园", "社团", "活动")):
        return "学校" if any(word in blob for word in ("到校", "入校", "arrive")) else "校园"
    if any(word in blob for word in ("起床", "洗漱", "早饭", "早餐", "睡前", "晚安")):
        return "宿舍" if stage == stages_mod.STAGE_COLLEGE else "家里"
    if kind == "sleep":
        return "宿舍" if stage == stages_mod.STAGE_COLLEGE else "家里"
    if kind == "rest":
        return "学校" if has_school else "家里"
    # 自由时段还没发生时，地点本身也待定，不能替她决定去哪里。
    return "待定"


def _is_blackout(row: Dict[str, Any]) -> bool:
    name = str(row.get("name") or "")
    rid = str(row.get("id") or "")
    return any(word in name for word in ("熄灯", "断电")) or "blackout" in rid


def _schedule_rows(snap: Dict[str, Any], state: Any = None, stage: Optional[str] = None) -> List[Dict[str, Any]]:
    """全天日程：从起床到睡前，每格都带「在哪、做什么、凭据/计划」。

    与原版不同：不再从第一节课截到最后自习；午间食堂、放学后自由时间、回家路上、
    晚间与大学熄灯断电都在列表里。只把整夜睡眠省略。实际活动只来自带生活 meta 的
    已入账事件（或旧快照 today.meals 的食堂明细）；未来一律写计划，不冒充当日经历。
    """
    today = snap.get("today") or {}
    timeline = [row for row in (today.get("timeline") or []) if isinstance(row, dict)]
    if not timeline:
        return []
    stage = stages_mod.normalize_stage(stage or _stage_of(state, snap))
    now = snap.get("now") or {}
    now_at = str(now.get("at") or "")
    records = _meaningful_records(snap, state)
    meals = [m for m in (today.get("meals") or []) if isinstance(m, dict)]
    rows: List[Dict[str, Any]] = []
    for row in timeline:
        kind = str(row.get("kind") or "")
        if kind == "sleep" and not _is_blackout(row):
            continue
        status = "now" if row.get("current") else ("done" if row.get("done") else "todo")
        start_min = _minutes_of(row.get("start"))
        end_min = _minutes_of(row.get("end"))
        minutes = (end_min - start_min) if (start_min is not None and end_min is not None) else 0
        subject = str(row.get("subject") or "") or None
        name = str(row.get("name") or "")
        rid = str(row.get("id") or "")
        what = subject or _activity_of(name, kind)
        rows.append({
            "id": rid, "name": name, "start": str(row.get("start") or ""), "end": str(row.get("end") or ""),
            "kind": kind, "subject": subject, "what": what, "status": status,
            "left_min": _as_int(now.get("left_minutes"), 0) if status == "now" else 0,
            "minutes": int(max(0, minutes)), "compact": bool(0 < minutes <= 10),
        })
    has_school = any(row["kind"] in _SCHOOL_KINDS for row in rows)
    has_evening_study = any(row["kind"] == "study" and (_minutes_of(row["start"]) or 0) >= 17 * 60 + 30 for row in rows)
    for row in rows:
        status = row["status"]
        name = str(row.get("name") or "")
        fallback_place = _planned_place(row, stage, has_school, has_evening_study)
        # 只有泛泛的「自由/空档」才保留为自由安排；回家路上等有明确内容的写法不被冲掉。
        generic_free = row["kind"] == "free" and any(word in name for word in ("自由", "空档"))
        planned_activity = "自由安排" if generic_free else (name if row["kind"] == "free" else row["what"])
        event = _record_for_row(row, records, meals, status, now_at) if now_at else None
        meta = (event or {}).get("meta") if isinstance((event or {}).get("meta"), dict) else {}
        canteen = meta.get("canteen") if isinstance(meta.get("canteen"), dict) else (event or {}).get("canteen")
        canteen = canteen if isinstance(canteen, dict) else {}
        campus = meta.get("campus") if isinstance(meta.get("campus"), dict) else {}
        narrative = meta.get("narrative") if isinstance(meta.get("narrative"), dict) else {}
        if event:
            place = str(canteen.get("venue") or campus.get("place") or narrative.get("place") or meta.get("place") or fallback_place)
            text = str((event or {}).get("text") or narrative.get("cue") or meta.get("action") or "").strip()
            # 楼下买了带走的早饭也是校外店家，但别让手帐写成坐在店里慢慢吃。
            takeaway = bool(canteen) and ("一边走一边吃" in text or "楼下早餐店买了" in str(canteen.get("reason") or ""))
            if takeaway:
                place = "楼下早餐店（路上吃）"
            if not text and canteen:
                text = "在%s吃了%s" % (place, str(canteen.get("dish") or "一餐"))
            if not text:
                text = planned_activity
            source = "canteen" if canteen else ("campus" if campus else "free_record")
            row.update({
                "location": place or "未记录", "activity": text, "evidence": text,
                "evidence_label": "生活记录", "source": source, "category": campus.get("category") or meta.get("scene") or "",
                "recorded": True, "is_recorded": True, "planned": False, "certainty": "recorded",
                "record_at": str((event or {}).get("at") or ""),
            })
            if canteen:
                row["meal"] = dict(canteen)
                venue = str(canteen.get("venue") or "")
                if takeaway:
                    row["meal"]["to_go"] = True
                    row["evidence_label"] = "楼下早餐带走记录"
                    if "一边走一边吃" in text:
                        row["meal"]["venue"] = "楼下早餐店·带走"
                else:
                    row["evidence_label"] = ("食堂记录" if "食堂" in venue else ("宿舍用餐记录" if any(w in venue for w in ("宿舍", "寝室")) else ("家里用餐记录" if "家" in venue else "校外用餐记录")))
            continue
        tentative = generic_free
        if status == "todo":
            label = "待定 · 尚未发生" if tentative else "计划 · 尚未发生"
            evidence = "只是给自己留的自由时间，具体做什么、去哪里还没定。" if tentative else "按今日作息安排，这段时间还没到。"
            certainty = "tentative" if tentative else "planned"
        elif status == "now":
            label = "自由安排 · 暂无具体记录" if tentative else "进行中 · 暂无具体记录"
            evidence = "这段时间正在进行，目前还没有具体的生活记录。" if tentative else "正在按日程进行，目前还没有具体的生活记录。"
            certainty = "tentative" if tentative else "planned"
        else:
            label = "已过去 · 暂无生活记录"
            evidence = "这段时间已经过去，没有留下具体的生活记录。" if tentative else "按今日日程已经过了这一段，但没有留下具体的生活记录。"
            certainty = "unrecorded"
        row.update({
            "location": fallback_place,
            "activity": planned_activity,
            "evidence": evidence, "evidence_label": label,
            "source": "schedule" if not tentative else "tentative",
            "category": "free" if row["kind"] == "free" else "",
            "recorded": False, "is_recorded": False, "planned": True, "certainty": certainty, "record_at": "",
        })
    return rows


def _schedule_day_stages(rows: List[Dict[str, Any]], stage: str, day_plan: str = "") -> List[Dict[str, Any]]:
    """把逐时段行收成普通用户先看的大段：几点在哪一段、这段发生了什么、接下来什么。"""
    if not rows:
        return []
    stage = stages_mod.normalize_stage(stage)
    buckets: List[Any] = []
    early_rows: List[Dict[str, Any]] = []
    if stage != stages_mod.STAGE_COLLEGE:
        # 零点后的尾巴是深夜，不属于「早晨」；大学已在下面按凌晨归组。
        early_rows = [row for row in rows if (_minutes_of(row.get("start")) or 0) < 5 * 60]
        rows = [row for row in rows if (_minutes_of(row.get("start")) or 0) >= 5 * 60]
    if stage == stages_mod.STAGE_COLLEGE:
        # 大学没有「放学后」这种统一钟声：按时间说上午、午间、晚间更自然。
        labels = (
            (5 * 60, "early", "凌晨"), (9 * 60, "morning", "早晨"), (12 * 60, "forenoon", "上午"),
            (14 * 60, "noon", "午间"), (18 * 60, "afternoon", "下午"), (22 * 60, "evening", "晚间"), (24 * 60 + 1, "night", "夜间"),
        )
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        titles: Dict[str, str] = {}
        for row in rows:
            minute = _minutes_of(row.get("start")) or 0
            key, title = next(((k, label) for edge, k, label in labels if minute < edge), ("night", "夜间"))
            grouped.setdefault(key, []).append(row)
            titles[key] = title
        buckets = [(key, titles[key], grouped[key]) for _, key, _ in labels if key in grouped]
    else:
        school_at = [i for i, row in enumerate(rows) if row.get("kind") in _SCHOOL_KINDS or row.get("id") == "arrive"]
        after_at = next((i for i, row in enumerate(rows) if row.get("id") == "after_school" or "放学" in str(row.get("name") or "")), None)
        if school_at or after_at is not None:
            first_in = min(school_at) if school_at else after_at
            if after_at is not None:
                in_end = after_at - 1
            else:
                daytime = [i for i in school_at if (_minutes_of(rows[i].get("start")) or 0) < 17 * 60 + 30]
                in_end = max(daytime) if daytime else first_in - 1
            after_start = max(first_in, in_end + 1)
            evening_at = next((i for i in range(after_start, len(rows)) if (
                (rows[i].get("kind") == "study" and (_minutes_of(rows[i].get("start")) or 0) >= 17 * 60 + 30)
                or rows[i].get("id") in ("home_evening", "before_sleep", "sleep_late", "night")
                or any(word in str(rows[i].get("name") or "") for word in ("晚自习", "晚间", "睡前", "洗漱", "熄灯", "断电"))
                or (_minutes_of(rows[i].get("start")) or 0) >= 20 * 60
            )), None)
            if first_in > 0:
                buckets.append(("morning", "早晨", rows[:first_in]))
            if in_end >= first_in:
                buckets.append(("inschool", "在校", rows[first_in:in_end + 1]))
            after_end = evening_at if evening_at is not None else len(rows)
            if after_start < after_end:
                buckets.append(("afterschool", "放学后", rows[after_start:after_end]))
            if evening_at is not None:
                buckets.append(("evening", "晚间", rows[evening_at:]))
        else:
            # 周末/休假日：不编「在校」和「放学」，只给一天的自然时段。
            morning = [row for row in rows if (_minutes_of(row.get("start")) or 0) < 12 * 60]
            daytime = [row for row in rows if 12 * 60 <= (_minutes_of(row.get("start")) or 0) < 18 * 60]
            evening = [row for row in rows if (_minutes_of(row.get("start")) or 0) >= 18 * 60]
            buckets = [(key, title, part) for key, title, part in (("morning", "早晨", morning), ("daytime", "白天", daytime), ("evening", "晚间", evening)) if part]
    if early_rows:
        buckets.insert(0, ("early", "凌晨", early_rows))
    status_labels = {"now": "此刻在这里", "done": "已经走过", "todo": "还没到", "mixed": "部分已过"}
    stages: List[Dict[str, Any]] = []
    for key, title, part in buckets:
        if not part:
            continue
        statuses = [row.get("status") for row in part]
        status = "now" if "now" in statuses else ("done" if all(s == "done" for s in statuses) else ("todo" if all(s == "todo" for s in statuses) else "mixed"))
        locations: List[str] = []
        actions: List[str] = []
        for row in part:
            loc = str(row.get("location") or "")
            if loc and loc not in locations:
                locations.append(loc)
            action = str(row.get("what") or row.get("activity") or "")
            if action and action not in actions:
                actions.append(action)
        actual = [str(row.get("evidence") or "") for row in part if row.get("is_recorded")]
        if actual:
            evidence = "；".join(actual[:3]) + ("；另有 %d 条生活记录" % (len(actual) - 3) if len(actual) > 3 else "")
        else:
            evidence = "这一段只有日程安排，还没有具体生活记录。"
        recorded_count = sum(1 for row in part if row.get("is_recorded"))
        summary = "%s–%s · %d 个时段" % (part[0].get("start"), part[-1].get("end"), len(part))
        if actual:
            summary += " · %d 条生活记录" % recorded_count
        else:
            summary += " · 暂无生活记录"
        activity_text = " → ".join(actions)
        stages.append({
            "id": key, "title": title, "start": str(part[0].get("start") or ""), "end": str(part[-1].get("end") or ""),
            "time": "%s–%s" % (part[0].get("start"), part[-1].get("end")),
            "rows": part, "location": " → ".join(locations[:6]) + (" → …" if len(locations) > 6 else ""),
            "activity": activity_text, "what": activity_text, "summary": summary,
            "status": status, "status_label": status_labels.get(status, status),
            "evidence": evidence, "recorded_count": recorded_count,
            "is_recorded": bool(recorded_count), "planned": any(row.get("planned") for row in part),
            "current": status == "now" or any(row.get("status") == "now" for row in part),
        })
    return stages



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
    - schedule / day_stages：今天的全天日程（逐时段在哪、做什么、实际记录或计划）与时段分组
    - errors：引擎钩子记下的异常（world.hooks.errors 会在 flush 时被清空，这里只读不写）
    """
    state = _state_of(world)
    profile = _display_profile(state, snap)
    stage = profile["stage"]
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
        memory_terms[day.isoformat()] = _term_label_of(day, semester_start, term, stage)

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

    schedule = _schedule_rows(snap, state=state, stage=stage)
    day_stages = _schedule_day_stages(schedule, stage)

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
        **profile,
        "semester_label": profile["semester_label"],
        "difficulty": difficulty,
        "difficulty_label": DIFFICULTY_LABEL.get(difficulty, difficulty),
        "total_weeks": _as_int(getattr(career, "total_weeks", 20), 20) or 20,
        "current_week": _as_int(meta.get("week_no"), 1) or 1,
        "semester_start": semester_start.isoformat() if semester_start else "",
        "memory_terms": memory_terms,
        "event_body": event_body,
        "schedule": schedule,
        "day_stages": day_stages,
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
    """任意周次的课表网格；旧高中沿用 timetable，初中/大学走 campus_runtime。

    返回值保持原契约，另带 stage/stage_label/grade_label/major/semester_label；
    大学课程名由专业与日期稳定推得，周日/周末按实际时段给，不拿高中课表套用。
    """
    state = _state_of(world)
    difficulty = _difficulty_of(state)
    stage = _stage_of(state)
    profile = _display_profile(state, {})
    seed = _as_int(getattr(world, "seed", 0), 0)
    if not seed:
        seed = _as_int(getattr(getattr(state, "meta", None), "seed", 0), 0)
    career = getattr(state, "career", None)
    total_weeks = _as_int(getattr(career, "total_weeks", 20), 20) or 20
    week_no = max(1, min(total_weeks, _as_int(week_no, 1) or 1))
    start = _semester_start_of(state)
    begin = (start + timedelta(days=(week_no - 1) * 7)) if start else None
    cfg = getattr(world, "cfg", None)
    table = timetable.build_week(seed, difficulty, week_no) if stage == stages_mod.STAGE_SENIOR else {}
    days_count = 7
    days: List[Dict[str, Any]] = []
    for weekday in range(days_count):
        day_date = (begin + timedelta(days=weekday)) if begin is not None else (date.today() + timedelta(days=weekday))
        cfg = getattr(world, "cfg", None)
        if stage == stages_mod.STAGE_SENIOR:
            plan = clock.day_kind(difficulty, weekday)
            bounds: Dict[str, Any] = {}
            if begin is not None:
                try:
                    bounds = rhythm.bounds(state, day_date, cfg)
                except Exception:  # noqa: BLE001 - 作息取不到就用默认表，别让课表打不开
                    bounds = {}
            slots = clock.slots_for_kind(plan, difficulty, **bounds)
            subjects = timetable.subjects_of(table, weekday)
            home = bool(clock.is_home_plan(plan))
            slot_rows = [
                {
                    "name": slot.name, "start": slot.start, "end": slot.end, "kind": slot.kind,
                    "subject": subjects[slot.period - 1] if slot.period and slot.period <= len(subjects) else None,
                }
                for slot in slots
            ]
        else:
            # 公开的学段感知入口；配置与 engine 一致。
            plan = campus_runtime.plan_kind_for(state, day_date, cfg)
            slots = list(campus_runtime.slots_for_day(state, day_date, cfg) or [])
            slot_rows = []
            subjects = []
            for slot in slots:
                subject = None
                if slot.kind == "class" or str(slot.id).startswith("period_"):
                    subject = campus_runtime.course_for(state, slot, stage=stage, day=day_date) or None
                    if subject and subject not in subjects:
                        subjects.append(subject)
                slot_rows.append({
                    "name": slot.name, "start": slot.start, "end": slot.end,
                    "kind": slot.kind, "subject": subject,
                })
            home = not any(row["kind"] in ("class", "study") for row in slot_rows)
        days.append({
            "weekday": weekday, "label": timetable.WEEKDAY_LABEL[weekday],
            "date": day_date.isoformat(), "plan": plan, "home": bool(home),
            "subjects": subjects, "slots": slot_rows,
        })

    current_week = _as_int(getattr(career, "week_no", 1), 1) or 1
    term = _as_int(getattr(career, "term", 1) or getattr(getattr(state, "meta", None), "term", 1), 1) or 1
    return {
        "week_no": week_no,
        "total_weeks": total_weeks,
        "difficulty": difficulty,
        "stage": stage,
        "stage_label": profile["stage_label"],
        "grade_label": profile["grade_label"],
        "major": profile["major"],
        "semester_label": calendar_mod.semester_label(term, stage),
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
        # 干预清单里的请假/刷题/翘晚自习沿的是高中规则；别的学段不下发这些按钮。
        if isinstance(snap.get("ui"), dict) and snap["ui"].get("stage") in (
            stages_mod.STAGE_JUNIOR, stages_mod.STAGE_COLLEGE,
        ):
            snap["actions"] = []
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

    @API("ui_token_usage", description="本插件真实模型调用用量：近 14 天摘要、分功能/分日与最近 30 笔")
    async def ui_token_usage(self) -> dict:
        """只读用量账本；不推进世界、不触发模型调用，也不改任何状态。"""
        ledger = getattr(self, "_usage", None)
        if ledger is None:
            return {"ok": False, "error": "用量账本尚未就绪，可以稍后重新查账"}
        try:
            raw_summary = ledger.summary(days=14)
            raw_recent = ledger.recent(30)
            versions = ledger.price_versions()
            summary = dict(raw_summary)
            features = summary.pop("by_feature", {}) or {}
            days = summary.pop("by_day", {}) or {}
            summary["estimated_cost_yuan"] = summary.pop("estimated_cost", None)
            versions = [str(item.get("version")) for item in versions if isinstance(item, dict) and item.get("version")]
            summary["pricing_version"] = ("；".join(versions) if versions else "未配置（只记实际用量）")
            summary["currency"] = summary.get("currency") or "CNY"
            by_feature = [_usage_totals({**row, "feature": key}) for key, row in features.items() if isinstance(row, dict)]
            by_feature.sort(key=lambda row: (-int(row.get("total_tokens") or 0), str(row.get("feature") or "")))
            by_day = []
            for day in sorted(days):
                item = _usage_totals(days[day])
                item["date"] = day
                by_day.append(item)
            return {
                "ok": True,
                "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "range_days": 14,
                "summary": summary,
                "by_feature": by_feature,
                "by_day": by_day,
                "recent": [_usage_row(row) for row in raw_recent],
            }
        except Exception as exc:  # noqa: BLE001 - 界面只收到可读错误，原因留在日志
            log.warning("读取 LLM 用量账本失败：%s: %s", type(exc).__name__, exc)
            return {"ok": False, "error": "用量账本暂时读不出来，可以稍后重新查账"}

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
        if _stage_of(state) != stages_mod.STAGE_SENIOR:
            return {"ok": False, "error": "当前学段未启用高中干预动作", "allowed": []}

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
