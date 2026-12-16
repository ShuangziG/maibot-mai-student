# -*- coding: utf-8 -*-
"""念头：自由时间不是「抽一句文案」，而是「她想做什么、能不能接上、做完怎么样」。

上一版的自由时间是一句话池：按趋势标签筛一遍，随机抽一句，写完就忘。
这样出来的一天没有连续性——昨天没拼完的模型今天不会接着拼，
今天已经刷了两小时手机还是会再刷一次，也没有任何偏好会累积。

这里换成和麦织同构的**漏斗**（顺序就是优先级）：

1. **硬闸门**：身体说了算。饿到一定程度只能去找吃的，累到一定程度只能歇着，
   压力大到一定程度不许再做题。
2. **接续**：有没做完的事优先接上（进度、被打断过、隔了几天都会加权），
   所以「昨天被打断没做完」会真的成为今天的理由。
3. **候选打分**：偏好（滑动平均的享受度）+ 兴趣契合 + 今天的平衡（同一类做太久扣分）
   + 时段合不合 + 精力够不够 + 状态契合。
4. **加权抽**：只定「下一件」，不排满整晚。随机流由调用方给（确定性）。
5. **硬校验**：validate_activity() —— 在家不许出现学校场景，时段不合的不许落地。
6. **结算**：进度推进 / 被打断 / 做完；偏好分数滑动更新；留下「接下来想干嘛」。

账全部落在 state.evolution["intent"]（纯 JSON、可重放、不写 wall-clock）。
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

STORE_KEY = "intent"
#: 最多留几条可接续的念头（多了就不是念头是待办清单）
KEEP_THREADS = 8
#: 每天的念头清单最多几条
KEEP_WISHES = 6
#: 平衡账留几天
KEEP_DAYS = 14

#: 偏好分数低于这个值就整类出局：做腻了的、做完更难受的，不该再被推荐
PREF_FLOOR = 0.25
#: 偏好滑动平均的新样本权重（0.35 = 三四次就能明显拉走）
PREF_ALPHA = 0.35
#: 心情低于或等于这个值，才会真的冒出「想找人说说话」的念头
SOCIAL_LOW_MOOD = 0.45

# ---------------------------------------------------------------- 一天里的哪一段

PERIOD_LATE = "late"
PERIOD_MORNING = "morning"
PERIOD_NOON = "noon"
PERIOD_AFTERNOON = "afternoon"
PERIOD_EVENING = "evening"
PERIODS = (PERIOD_MORNING, PERIOD_NOON, PERIOD_AFTERNOON, PERIOD_EVENING, PERIOD_LATE)


def period_of(slot: Any) -> str:
    """这个时段落在一天里的哪一段。只影响「能做哪些事」，不是制度。

    零点到五点那段是「还没睡」的尾巴（熬夜拖过零点），归 morning 会冒出
    「起来先灌了半杯水」这种一睁眼的话，所以单列为 late。
    """
    try:
        start = int(getattr(slot, "start_min", 0) or 0)
    except (TypeError, ValueError):
        start = 0
    if start < 5 * 60:
        return PERIOD_LATE
    if start < 11 * 60:
        return PERIOD_MORNING
    if start < 14 * 60:
        return PERIOD_NOON
    if start < 18 * 60:
        return PERIOD_AFTERNOON
    if start < 21 * 60:
        return PERIOD_EVENING
    return PERIOD_LATE


PERIOD_LABEL = {
    PERIOD_MORNING: "上午", PERIOD_NOON: "中午", PERIOD_AFTERNOON: "下午",
    PERIOD_EVENING: "傍晚到晚上", PERIOD_LATE: "夜里很晚了",
}

# ---------------------------------------------------------------- 活动表

#: 能量档：low = 累成什么样都能做；high = 要有精神才做得动
ENERGY_LOW = "low"
ENERGY_MID = "mid"
ENERGY_HIGH = "high"


@dataclass(frozen=True)
class Activity:
    """一类可以做的事。数据，不是 if 堆。"""

    tag: str
    label: str                      # 给人看的名字（WebUI / prompt 用）
    min_minutes: int                # 时间太短就做不成
    periods: Tuple[str, ...]        # 允许的时段
    energy: str = ENERGY_MID
    #: 交给 sim/home_life 的句子池标签（那边按标签取一句具体的话）
    pool_tags: Tuple[str, ...] = ()
    #: 会不会形成「可接续的念头」
    thread: bool = False
    valence: float = 0.0
    weight: float = 0.8
    #: 落地到事件 meta 的数值效果（引擎会统一乘 EVENT_EFFECT_SCALE）
    effects: Dict[str, float] = field(default_factory=dict)


ACTIVITIES: Tuple[Activity, ...] = (
    Activity("rest", "歇着", 15, PERIODS, ENERGY_LOW,
             pool_tags=("tired", "low", "quiet", "noon", "late"),
             valence=-0.05, weight=0.75,
             effects={"fatigue": -0.06, "stress": -0.04}),
    Activity("scroll", "刷手机", 15, PERIODS, ENERGY_LOW,
             pool_tags=("phone", "late", "quiet"),
             valence=-0.08, weight=0.7,
             effects={"mood": 0.02, "focus": -0.04}),
    Activity("snack", "找点吃的", 15, (PERIOD_NOON, PERIOD_AFTERNOON, PERIOD_EVENING, PERIOD_LATE),
             ENERGY_LOW, pool_tags=("hungry",), valence=0.10, weight=0.85,
             effects={"hunger": -0.18, "mood": 0.04}),
    Activity("hobby", "弄自己的爱好", 40,
             (PERIOD_MORNING, PERIOD_NOON, PERIOD_AFTERNOON, PERIOD_EVENING, PERIOD_LATE),
             ENERGY_MID, pool_tags=("hobby",), thread=True,
             valence=0.36, weight=1.3,
             effects={"mood": 0.10, "stress": -0.08}),
    Activity("study", "补作业", 40,
             (PERIOD_MORNING, PERIOD_NOON, PERIOD_AFTERNOON, PERIOD_EVENING, PERIOD_LATE),
             ENERGY_HIGH, pool_tags=("study",), thread=True,
             valence=0.06, weight=1.0,
             effects={"focus": 0.05, "stress": 0.05, "fatigue": 0.04}),
    Activity("social", "找人说话", 20, (PERIOD_NOON, PERIOD_AFTERNOON, PERIOD_EVENING, PERIOD_LATE),
             ENERGY_MID, pool_tags=("chat", "good"), valence=0.22, weight=1.05,
             effects={"mood": 0.08, "stress": -0.05}),
    Activity("chores", "顺手做点家务", 20, (PERIOD_NOON, PERIOD_AFTERNOON, PERIOD_EVENING),
             ENERGY_MID, pool_tags=("home",), valence=0.08, weight=0.8,
             effects={"mood": 0.03, "stress": -0.02}),
    Activity("outdoors", "出门走走", 40, (PERIOD_MORNING, PERIOD_NOON, PERIOD_AFTERNOON, PERIOD_EVENING),
             ENERGY_MID, pool_tags=("outdoors", "good"), valence=0.28, weight=1.1,
             effects={"mood": 0.09, "stress": -0.10, "fatigue": -0.03}),
)

_BY_TAG: Dict[str, Activity] = {a.tag: a for a in ACTIVITIES}


def activity_of(tag: str) -> Optional[Activity]:
    return _BY_TAG.get(str(tag or ""))


#: 兴趣标签 -> 「那件没做完的事」叫什么。兴趣名字来自 sim/evolution.py 的池子；
#: 这里只负责把它说成一件具体的事，认不出来就退回通用说法。
THREAD_TITLE: Dict[str, str] = {
    "拼模型": "那个没拼完的模型",
    "画画": "画了一半的那张",
    "写手账": "手帐本上没贴完的那几页",
    "折纸": "折到一半的那只纸鹤",
    "养小盆栽": "阳台上那盆小东西",
    "写小代码": "写着玩的那段小程序",
    "做饭": "想试试的那道菜",
    "看小说": "没看完的那本小说",
    "看番": "没追完的那部番",
    "看美剧": "没看完的那季剧",
    "看科普视频": "收藏夹里那个长视频",
    "看历史书": "翻到一半的那本历史书",
    "看地图": "那张摊开的地图",
    "看新闻": "攒了一周的新闻",
    "听歌": "歌单里没听完的那几首",
    "刷短视频": "刷到一半的那个合集",
    "打篮球": "楼下那半场球",
    "跑步": "没跑完的那条路线",
    "打羽毛球": "约好的那场球",
    "打乒乓": "球台边那几局",
    "琢磨难题": "那道一直没做出来的题",
}
#: 认不出兴趣名时的兜底
THREAD_TITLE_FALLBACK = "手头那件自己的事"

#: 接着做一件事时说的话（按活动种类）。{t} 是那件事的名字。
THREAD_LINES: Dict[str, Tuple[str, ...]] = {
    "hobby": (
        "接着弄{t}，一坐下就忘了时间",
        "又翻出{t}，这次比上次顺",
        "{t}弄到一半，脖子酸了才抬头",
        "对着{t}发了会儿呆，然后接着做",
    ),
    "study": (
        "摊开{t}，做完一道划掉一道",
        "{t}写了大半，剩下的留到明天",
        "对着{t}卡了十分钟，突然想通了",
    ),
}

#: 做完一件事时说的话
DONE_LINES: Tuple[str, ...] = (
    "{t}终于弄完了，盯着看了半天",
    "{t}收尾了，比想象中快",
    "把{t}做完了，屋里好像都亮了一点",
)

#: 被打断时说的话
BREAK_LINES: Tuple[str, ...] = (
    "{t}做到一半被叫走，只能先放着",
    "{t}还差一点，时间不够了",
    "{t}停在一半的地方，想着等会儿再弄",
)


# ---------------------------------------------------------------- 存与取

def _store(state: Any) -> Dict[str, Any]:
    evolution = getattr(state, "evolution", None)
    if not isinstance(evolution, dict):
        return {}
    store = evolution.get(STORE_KEY)
    if not isinstance(store, dict):
        store = {}
        evolution[STORE_KEY] = store
    return store


def _seed(state: Any) -> int:
    try:
        return int(getattr(getattr(state, "meta", None), "seed", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _day_text(day: Any) -> str:
    if isinstance(day, (date, datetime)):
        return day.isoformat()[:10]
    return str(day or "")[:10]


def _is_legacy_seeded_wish(row: Dict[str, Any]) -> bool:
    """旧版每天硬塞的社交/家务占位；新版生成的真实念头都带 origin。"""
    return (not row.get("origin") and str(row.get("tag") or "") in ("social", "chores"))


def threads(state: Any) -> List[Dict[str, Any]]:
    rows = _store(state).get("threads")
    return [dict(r) for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def wishes(state: Any) -> List[Dict[str, Any]]:
    rows = _store(state).get("wishes")
    return ([dict(r) for r in rows if isinstance(r, dict) and not _is_legacy_seeded_wish(r)]
            if isinstance(rows, list) else [])


def prefs(state: Any) -> Dict[str, float]:
    rows = _store(state).get("pref")
    if not isinstance(rows, dict):
        return {}
    out: Dict[str, float] = {}
    for key, value in rows.items():
        try:
            out[str(key)] = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            continue
    return out


def pref(state: Any, tag: str) -> float:
    """某类活动的偏好分。没做过的事给一个中性偏上的初值（人愿意试新东西）。"""
    return float(prefs(state).get(str(tag), 0.55))


def balance(state: Any, day: Any) -> Dict[str, Any]:
    """今天的平衡账：每类活动已经花了多少分钟、连续做了几次。"""
    rows = _store(state).get("balance")
    key = _day_text(day)
    if isinstance(rows, dict) and isinstance(rows.get(key), dict):
        return dict(rows[key])
    return {}


def _save_threads(state: Any, rows: List[Dict[str, Any]]) -> None:
    store = _store(state)
    store["threads"] = rows[-KEEP_THREADS:]


def _save_wishes(state: Any, rows: List[Dict[str, Any]]) -> None:
    store = _store(state)
    store["wishes"] = rows[-KEEP_WISHES:]


def social_wanted(state: Any) -> bool:
    """此刻是否真的有点闷、想找人说说话。"""
    return _needs(state)["mood"] <= SOCIAL_LOW_MOOD


def _save_pref(state: Any, tag: str, value: float) -> None:
    store = _store(state)
    rows = store.get("pref")
    if not isinstance(rows, dict):
        rows = {}
        store["pref"] = rows
    rows[str(tag)] = round(max(0.0, min(1.0, float(value))), 4)


def _save_balance(state: Any, day: Any, tag: str, minutes: int, streak: int) -> None:
    store = _store(state)
    rows = store.get("balance")
    if not isinstance(rows, dict):
        rows = {}
        store["balance"] = rows
    key = _day_text(day)
    day_row = rows.get(key)
    if not isinstance(day_row, dict):
        day_row = {}
        rows[key] = day_row
    minutes_map = day_row.get("minutes")
    if not isinstance(minutes_map, dict):
        minutes_map = {}
        day_row["minutes"] = minutes_map
    minutes_map[str(tag)] = int(minutes_map.get(str(tag), 0) or 0) + max(0, int(minutes))
    streak_map = day_row.get("streak")
    if not isinstance(streak_map, dict):
        streak_map = {}
        day_row["streak"] = streak_map
    streak_map[str(tag)] = int(streak)
    day_row["last"] = str(tag)
    for old in sorted(rows.keys())[:-KEEP_DAYS]:
        rows.pop(old, None)


# ---------------------------------------------------------------- 上下文与决定

@dataclass
class Ctx:
    """一个自由时段的样子。决策只看它，不看时段表本身。"""

    slot_id: str = ""
    minutes: int = 60
    period: str = PERIOD_AFTERNOON
    place: str = "家"
    home: bool = True
    day: str = ""
    now_iso: str = ""


@dataclass
class Decision:
    """「下一件」：只定一件，做完再想下一件。"""

    tag: str
    label: str
    action: str = ""            # 一句话（已按线程/句子池落定）
    why: str = ""               # 为什么是它（WebUI 与 prompt 都要用）
    gate: str = ""              # 触发的硬闸门（"" = 没有）
    thread_id: str = ""
    title: str = ""
    progress: float = 0.0       # 做完这一段之后的进度
    progress_delta: float = 0.0
    completed: bool = False
    interrupted: bool = False
    next_action: str = ""       # 留给下一段的念头
    pool_tags: Tuple[str, ...] = ()
    valence: float = 0.0
    weight: float = 0.8
    effects: Dict[str, float] = field(default_factory=dict)

    def to_meta(self) -> Dict[str, Any]:
        return {
            "intent": True,
            "intent_tag": self.tag,
            "intent_label": self.label,
            "why": self.why,
            "gate": self.gate,
            "thread_id": self.thread_id,
            "title": self.title,
            "progress": round(float(self.progress), 3),
            "completed": bool(self.completed),
            "interrupted": bool(self.interrupted),
            "next_action": self.next_action,
        }


# ---------------------------------------------------------------- 硬闸门

def _needs(state: Any) -> Dict[str, float]:
    needs = getattr(state, "needs", None)
    out: Dict[str, float] = {}
    for key in ("fatigue", "sleep_debt", "hunger", "stress", "mood", "focus", "health"):
        try:
            out[key] = max(0.0, min(1.0, float(getattr(needs, key, 0.4))))
        except (TypeError, ValueError):
            out[key] = 0.4
    return out


def hard_gate(state: Any, ctx: Ctx) -> Tuple[Optional[str], str]:
    """身体说了算的那几条。返回 (活动标签, 理由)；没触发就 (None, "")。

    顺序有意：先饿（饿着什么都做不好），再困（困了只能歇），再压力（压力顶满不许做题）。
    """
    n = _needs(state)
    if n["hunger"] >= 0.72 and ctx.period != PERIOD_MORNING:
        return "snack", "饿得有点撑不住了，先找点吃的"
    if n["fatigue"] >= 0.82 or n["sleep_debt"] >= 0.78:
        return "rest", "累成这样，什么都不想干"
    if n["stress"] >= 0.80:
        return "rest", "心里太乱，先缓一缓"
    if ctx.minutes < 15:
        return "rest", "只剩几分钟，什么也做不成"
    return None, ""


# ---------------------------------------------------------------- 候选打分

def _energy_ok(activity: Activity, n: Dict[str, float]) -> bool:
    if activity.energy == ENERGY_LOW:
        return True
    tired = max(n["fatigue"], n["sleep_debt"])
    if activity.energy == ENERGY_HIGH:
        # 压力顶满的时候，再「补作业」只会更糟——这不是偏好问题，是硬约束
        return tired < 0.62 and n["focus"] >= 0.35 and n["stress"] < 0.80
    return tired < 0.78


def _state_fit(activity: Activity, n: Dict[str, float]) -> float:
    """状态契合度：-0.6 ~ +0.6。累的时候「歇着」加分，「补作业」扣分。"""
    tired = max(n["fatigue"], n["sleep_debt"])
    if activity.tag == "rest":
        return 0.55 * tired - 0.15
    if activity.tag == "scroll":
        return 0.35 * tired + 0.20 * (1.0 - n["focus"])
    if activity.tag == "snack":
        return 1.2 * n["hunger"] - 0.35
    if activity.tag == "study":
        return 0.55 * n["focus"] + 0.25 * n["stress"] - 0.60 * tired
    if activity.tag == "hobby":
        return 0.35 * n["mood"] - 0.25 * tired + 0.10
    if activity.tag == "social":
        return 0.40 * (1.0 - n["mood"]) + 0.20 * n["stress"] - 0.10
    if activity.tag == "outdoors":
        return 0.45 * n["stress"] + 0.20 * n["mood"] - 0.40 * tired
    if activity.tag == "chores":
        return 0.15 * n["mood"] - 0.25 * tired
    return 0.0


def _interest_fit(state: Any, activity: Activity) -> Tuple[float, str]:
    """兴趣契合：她最强的那门爱好给 hobby 加分，并把它带进线程标题。"""
    if activity.tag != "hobby":
        return 0.0, ""
    try:
        top = getattr(getattr(state, "self_state", None), "top_interests", lambda n: [])(2) or []
    except Exception:  # noqa: BLE001
        top = []
    if not top:
        return 0.0, ""
    name = str(top[0][0])
    strength = float(top[0][1])
    return 0.60 * min(1.0, strength), name


def _balance_penalty(state: Any, ctx: Ctx, tag: str) -> float:
    """今天已经在这类事上花了多少、是不是连着做——人不会一直做同一件事。"""
    row = balance(state, ctx.day)
    minutes = 0
    streak = 0
    if isinstance(row.get("minutes"), dict):
        minutes = int(row["minutes"].get(tag, 0) or 0)
    if isinstance(row.get("streak"), dict):
        streak = int(row["streak"].get(tag, 0) or 0)
    last = str(row.get("last") or "")
    penalty = min(0.6, minutes / 240.0)
    if last == tag:
        penalty += 0.12 * min(4, streak)
    return penalty


def _thread_bonus(state: Any, ctx: Ctx, tag: str) -> Tuple[float, Dict[str, Any]]:
    """接续加权：有没做完的念头就优先接上，隔得越近越想接。"""
    best: Dict[str, Any] = {}
    best_score = 0.0
    for row in threads(state):
        if str(row.get("status") or "") != "active" or str(row.get("tag") or "") != tag:
            continue
        score = 0.30
        if row.get("interrupted"):
            score += 0.25
        last = str(row.get("last") or "")
        try:
            gap = (date.fromisoformat(ctx.day[:10]) - date.fromisoformat(last[:10])).days
        except (TypeError, ValueError):
            gap = 1
        score += 0.20 if gap <= 1 else (0.08 if gap <= 3 else -0.10)
        score += 0.20 * float(row.get("progress") or 0.0)
        if score > best_score:
            best_score, best = score, row
    return best_score, best


def candidates(state: Any, ctx: Ctx) -> List[Tuple[Activity, float, str, Dict[str, Any]]]:
    """给出此刻可做的事，按分数排好。返回 (活动, 分数, 理由, 线程)。"""
    n = _needs(state)
    out: List[Tuple[Activity, float, str, Dict[str, Any]]] = []
    for activity in ACTIVITIES:
        if ctx.period not in activity.periods:
            continue
        if ctx.minutes < activity.min_minutes:
            continue
        if not _energy_ok(activity, n):
            continue
        if pref(state, activity.tag) < PREF_FLOOR:
            continue                      # 做腻了/做完更难受的，整类出局
        score = 0.50 + pref(state, activity.tag) * 0.55
        fit = _state_fit(activity, n)
        score += fit
        bonus, interest = _interest_fit(state, activity)
        score += bonus
        penalty = _balance_penalty(state, ctx, activity.tag)
        score -= penalty
        thread_score, thread = _thread_bonus(state, ctx, activity.tag)
        score += thread_score
        why = _explain(activity, n, interest, penalty, thread, thread_score)
        out.append((activity, score, why, thread))
    out.sort(key=lambda row: -row[1])
    return out


def _explain(activity: Activity, n: Dict[str, float], interest: str,
             penalty: float, thread: Dict[str, Any], thread_score: float) -> str:
    """把「为什么是它」说成人话。WebUI 的那一行小字就是它。"""
    if thread and thread_score > 0:
        if thread.get("interrupted"):
            return "上次被打断没做完"
        return "还没做完，想接着弄"
    if activity.tag == "hobby" and interest:
        return "这门爱好这阵子正热着"
    if activity.tag == "rest" and (n["fatigue"] >= 0.6 or n["sleep_debt"] >= 0.6):
        return "身体在喊累"
    if activity.tag == "snack" and n["hunger"] >= 0.5:
        return "饿了"
    if activity.tag == "study" and n["focus"] >= 0.55:
        return "现在脑子还清醒"
    if activity.tag == "social" and n["mood"] <= SOCIAL_LOW_MOOD:
        return "想找人说说话"
    if activity.tag == "outdoors" and n["stress"] >= 0.5:
        return "屋里太闷，想出去透口气"
    if penalty >= 0.3:
        return "今天这类事做够了，换换"
    return "就是想做"


# ---------------------------------------------------------------- 硬校验

#: 这些词只属于学校。在家的自由时间出现它们，说明决策被污染了。
SCHOOL_WORDS = ("教室", "晚自习", "早读", "课间", "上课铃", "班主任", "食堂",
                "宿舍", "操场", "点名", "值日", "讲台", "试卷", "月考")


def validate_activity(tag: str, text: str, ctx: Ctx) -> Optional[str]:
    """硬校验：返回问题描述；None 表示通过。

    引擎的决定可以被覆盖（比如 LLM 改写），但不能被改成一个不合法的样子。
    """
    activity = activity_of(tag)
    if activity is None:
        return "不认识的活动：%s" % tag
    if ctx.home and any(word in str(text or "") for word in SCHOOL_WORDS):
        return "在家的时间里出现了学校场景"
    if ctx.period not in activity.periods:
        return "%s 不该出现在%s" % (activity.label, PERIOD_LABEL.get(ctx.period, ctx.period))
    if ctx.minutes < activity.min_minutes:
        return "%s 需要 %d 分钟，这段只有 %d 分钟" % (
            activity.label, activity.min_minutes, ctx.minutes)
    if not str(text or "").strip():
        return "没有内容"
    return None


# ---------------------------------------------------------------- 决策

def _thread_title_for(state: Any, activity: Activity, r: random.Random) -> str:
    if activity.tag == "hobby":
        bonus_name = _interest_fit(state, activity)[1]
        return THREAD_TITLE.get(bonus_name, THREAD_TITLE_FALLBACK)
    if activity.tag == "study":
        subject = _weak_subject(state)
        return "%s那套没做完的题" % subject if subject else "那套没做完的题"
    return activity.label


def _weak_subject(state: Any) -> str:
    """挑一科最该补的：能力低、或者情绪最差的。"""
    try:
        vitae = getattr(state, "vitae", None)
        ability = dict(getattr(vitae, "ability", {}) or {})
        emotion = dict(getattr(vitae, "emotion", {}) or {})
    except Exception:  # noqa: BLE001
        return ""
    if not ability:
        return ""
    ranked = sorted(ability.keys(),
                    key=lambda s: (float(ability.get(s, 0.5)) + 0.25 * float(emotion.get(s, 0.0)), s))
    return str(ranked[0]) if ranked else ""


def _new_thread_id(state: Any, ctx: Ctx, tag: str) -> str:
    return "%s-%s-%d" % (tag, _day_text(ctx.day).replace("-", ""), len(threads(state)) + 1)


def _progress_step(activity: Activity, ctx: Ctx, r: random.Random) -> float:
    """这一段能推进多少。时间越长、越投入，推得越多。"""
    base = 0.22 + 0.16 * r.random()
    if activity.tag == "hobby":
        base += 0.06
    if ctx.minutes >= 90:
        base += 0.08
    return round(min(0.55, base), 3)


def decide(state: Any, ctx: Ctx, r: random.Random) -> Decision:
    """只定「下一件」。硬闸门 → 接续 → 候选打分 → 加权抽 → 硬校验。"""
    gate_tag, gate_why = hard_gate(state, ctx)
    if gate_tag:
        activity = _BY_TAG[gate_tag]
        decision = Decision(tag=activity.tag, label=activity.label, gate=gate_why,
                            why=gate_why, pool_tags=activity.pool_tags,
                            valence=activity.valence, weight=activity.weight,
                            effects=dict(activity.effects))
        decision.action = ""
        return decision

    ranked = candidates(state, ctx)
    if not ranked:
        # 全部被闸门/时段/偏好排除：退回「歇着」，永远有下一件，只是这一件是歇着
        activity = _BY_TAG["rest"]
        return Decision(tag="rest", label=activity.label, why="没有特别想做的",
                        pool_tags=activity.pool_tags, valence=activity.valence,
                        weight=activity.weight, effects=dict(activity.effects))

    top = ranked[:3]
    weights = [(row, max(0.05, row[1] + 0.25)) for row in top]
    total = sum(w for _, w in weights)
    roll = r.random() * total
    picked, score, why, thread = top[0]
    acc = 0.0
    for row, weight in weights:
        acc += weight
        if roll < acc:
            picked, score, why, thread = row
            break

    activity = picked
    decision = Decision(tag=activity.tag, label=activity.label, why=why,
                        pool_tags=activity.pool_tags, valence=activity.valence,
                        weight=activity.weight, effects=dict(activity.effects))
    if activity.thread:
        if thread:
            decision.thread_id = str(thread.get("id") or "")
            decision.title = str(thread.get("title") or "")
            decision.progress = float(thread.get("progress") or 0.0)
        else:
            decision.thread_id = _new_thread_id(state, ctx, activity.tag)
            decision.title = _thread_title_for(state, activity, r)
            decision.progress = 0.0
        step = _progress_step(activity, ctx, r)
        decision.progress_delta = step
        decision.progress = min(1.0, decision.progress + step)
        # 时间太短就只够「摸一下」，做完是不可能的
        decision.completed = decision.progress >= 1.0
        decision.interrupted = (not decision.completed
                               and ctx.minutes < activity.min_minutes + 25)
        if decision.completed:
            decision.next_action = ""
        elif decision.interrupted:
            decision.next_action = "等会儿接着弄「%s」" % decision.title
        else:
            decision.next_action = "明天接着弄「%s」" % decision.title
    return decision


# ---------------------------------------------------------------- 结算

def _line(kind: str, title: str, r: random.Random) -> str:
    if kind == "done":
        return str(r.choice(DONE_LINES)).format(t=title)
    if kind == "break":
        return str(r.choice(BREAK_LINES)).format(t=title)
    pool = THREAD_LINES.get(kind) or THREAD_LINES.get("hobby") or ()
    return str(r.choice(pool)).format(t=title) if pool else "接着弄%s" % title


def compose(decision: Decision, r: random.Random) -> str:
    """把决定写成一句具体的话（线程类用线程的说法，其余交给句子池）。"""
    if not decision.title:
        return ""
    if decision.completed:
        return _line("done", decision.title, r)
    if decision.interrupted:
        return _line("break", decision.title, r)
    return _line(decision.tag if decision.tag in THREAD_LINES else "hobby", decision.title, r)


def _enjoyment(state: Any, decision: Decision, ctx: Ctx) -> float:
    """这件事做完她有多舒服（0..1）。偏好分数的滑动平均就吃这个。"""
    n = _needs(state)
    base = 0.55 + 0.35 * float(decision.valence)
    if decision.gate:
        base -= 0.15                      # 被身体逼着做的事，谈不上享受
    if decision.completed:
        base += 0.15
    if decision.interrupted:
        base -= 0.10
    base += 0.10 * (n["mood"] - 0.5)
    return max(0.0, min(1.0, base))


def settle(state: Any, decision: Decision, ctx: Ctx, r: random.Random) -> None:
    """把结果落账：进度、偏好、平衡、念头清单。"""
    rows = threads(state)
    if decision.thread_id:
        found = None
        for row in rows:
            if str(row.get("id") or "") == decision.thread_id:
                found = row
                break
        if found is None:
            found = {
                "id": decision.thread_id, "tag": decision.tag, "title": decision.title,
                "progress": 0.0, "segments": 0, "minutes": 0, "status": "active",
                "created": _day_text(ctx.day), "last": _day_text(ctx.day),
                "interrupted": False, "enjoy": 0.5,
            }
            rows.append(found)
        found["progress"] = round(float(decision.progress), 3)
        found["segments"] = int(found.get("segments") or 0) + 1
        found["minutes"] = int(found.get("minutes") or 0) + max(0, int(ctx.minutes))
        found["last"] = _day_text(ctx.day)
        found["interrupted"] = bool(decision.interrupted)
        found["enjoy"] = round(_enjoyment(state, decision, ctx), 3)
        found["next_action"] = decision.next_action
        if decision.completed:
            found["status"] = "done"
            found["why"] = "做完了"
        # 做完的念头从账里淡出：留着只是占位置
        rows = [row for row in rows if str(row.get("status") or "") != "done"][-KEEP_THREADS:]
        _save_threads(state, rows)

    old = pref(state, decision.tag)
    _save_pref(state, decision.tag, old * (1.0 - PREF_ALPHA) + _enjoyment(state, decision, ctx) * PREF_ALPHA)

    row = balance(state, ctx.day)
    streak = int((row.get("streak") or {}).get(decision.tag, 0) or 0) if isinstance(row.get("streak"), dict) else 0
    _save_balance(state, ctx.day, decision.tag, int(ctx.minutes),
                  streak + 1 if str(row.get("last") or "") == decision.tag else 1)

    _touch_wishes(state, ctx, decision)


# ---------------------------------------------------------------- 今天的念头清单

def _touch_wishes(state: Any, ctx: Ctx, decision: Decision) -> None:
    """把决定映射到「今天的念头」上：做完的勾掉，正在做的标出来，拖着的留到明天。"""
    rows = wishes(state)
    if not rows:
        return
    for row in rows:
        if (str(row.get("tag") or "") == decision.tag
                and str(row.get("status") or "") in ("todo", "now", "dragging")):
            done = decision.completed or not decision.thread_id
            row["status"] = "done" if done else "now"
            row["note"] = "做完了" if done else "正在做"
            break
    _save_wishes(state, rows)


def _sync_social_wish(state: Any, rows: List[Dict[str, Any]], key: str) -> List[Dict[str, Any]]:
    """按真实心情维护当天的社交念头；不碰旧版没有 origin 的占位。"""
    if not social_wanted(state):
        return [row for row in rows if not (
            str(row.get("day") or "") == key
            and str(row.get("tag") or "") == "social"
            and str(row.get("origin") or "") == "needs"
            and str(row.get("status") or "") in ("todo", "dragging", "now")
        )]
    if any(str(row.get("day") or "") == key and str(row.get("tag") or "") == "social"
           for row in rows):
        return rows
    if len(rows) < KEEP_WISHES:
        rows.append({
            "id": "wish-%s-social" % key, "day": key, "tag": "social",
            "text": "找人说说话", "status": "todo",
            "note": "心里闷闷的，想找人说说话", "origin": "needs",
        })
    return rows


def ensure_wishes(state: Any, day: Any, r: random.Random) -> List[Dict[str, Any]]:
    """今天的念头清单：每天只生成一次，之后由决定去勾。

    清单不是计划表——它只是「她今天脑子里转着的几件事」，明天会重写。
    """
    key = _day_text(day)
    rows = wishes(state)
    if not (rows and str(rows[0].get("day") or "") == key):
        fresh: List[Dict[str, Any]] = []
        # 1) 没做完的念头：直接进清单
        for row in threads(state):
            if str(row.get("status") or "") != "active":
                continue
            fresh.append({
                "id": "wish-%s-%s" % (key, str(row.get("id") or "")),
                "day": key, "tag": str(row.get("tag") or ""),
                "text": "接着弄「%s」" % str(row.get("title") or "那件事"),
                "status": "todo", "origin": "thread",
                "note": "上次被打断" if row.get("interrupted") else "还没做完",
            })
        # 2) 昨天没勾掉的：拖着
        for row in rows:
            if str(row.get("status") or "") in ("todo", "now") and len(fresh) < KEEP_WISHES:
                fresh.append({
                    "id": "wish-%s-drag-%d" % (key, len(fresh)),
                    "day": key, "tag": str(row.get("tag") or ""),
                    "text": str(row.get("text") or ""), "status": "dragging",
                    "note": "昨天就说了，今天还是没动",
                    "origin": str(row.get("origin") or "thread"),
                })
        rows = fresh
    rows = _sync_social_wish(state, rows, key)
    _save_wishes(state, rows)
    return rows


def complete_social_wish(state: Any, day: Any, note: str = "说过了") -> Optional[Dict[str, Any]]:
    """确认主动聊过之后，把当天真实的社交念头勾掉；没有对应念头就不造一条。"""
    key = _day_text(day)
    rows = wishes(state)
    for row in rows:
        if (str(row.get("day") or "") == key and str(row.get("tag") or "") == "social"
                and str(row.get("status") or "") in ("todo", "dragging", "now")):
            row["status"] = "done"
            row["note"] = str(note or "说过了")
            _save_wishes(state, rows)
            return dict(row)
    return None


# ---------------------------------------------------------------- 她主动说过什么

def said(state: Any) -> Dict[str, Any]:
    """主动开口的账：今天说了几次、上一次什么时候说的、说了什么、为什么说。"""
    row = _store(state).get("said")
    return dict(row) if isinstance(row, dict) else {}


def record_said(state: Any, text: str, why: str, at_iso: str, day: Any) -> Dict[str, Any]:
    """记一次主动开口。计数按天归零，重启后额度不会丢。"""
    store = _store(state)
    row = said(state)
    key = _day_text(day)
    if str(row.get("day") or "") != key:
        row["day"] = key
        row["count"] = 0
    row["count"] = int(row.get("count") or 0) + 1
    row["last_at"] = str(at_iso or "")
    row["last_text"] = str(text or "")
    row["last_why"] = str(why or "")
    store["said"] = row
    return row


def said_today(state: Any, day: Any) -> int:
    row = said(state)
    if str(row.get("day") or "") != _day_text(day):
        return 0
    return int(row.get("count") or 0)


# ---------------------------------------------------------------- 给 WebUI 看

def view(state: Any, day: Any) -> Dict[str, Any]:
    """WebUI 要的三块：正在过的那件事、今天的念头、偏好与平衡。"""
    rows = threads(state)
    active = [row for row in rows if str(row.get("status") or "") == "active"]
    active.sort(key=lambda row: (-float(row.get("progress") or 0.0), str(row.get("last") or "")))
    current = active[0] if active else None
    bal = balance(state, day)
    return {
        "thread": {
            "id": str(current.get("id") or ""),
            "tag": str(current.get("tag") or ""),
            "title": str(current.get("title") or ""),
            "progress": round(float(current.get("progress") or 0.0), 3),
            "segments": int(current.get("segments") or 0),
            "minutes": int(current.get("minutes") or 0),
            "interrupted": bool(current.get("interrupted")),
            "why": "上次被打断没做完" if current.get("interrupted") else "还没做完，想接着弄",
            "next_action": str(current.get("next_action") or ""),
        } if current else None,
        "threads": [
            {
                "id": str(row.get("id") or ""), "tag": str(row.get("tag") or ""),
                "title": str(row.get("title") or ""),
                "progress": round(float(row.get("progress") or 0.0), 3),
                "segments": int(row.get("segments") or 0),
                "status": str(row.get("status") or ""),
            }
            for row in rows
        ],
        "wishes": [
            {
                "id": str(row.get("id") or ""), "tag": str(row.get("tag") or ""),
                "text": str(row.get("text") or ""), "status": str(row.get("status") or "todo"),
                "note": str(row.get("note") or ""),
            }
            for row in wishes(state)
        ],
        "pref": {k: round(v, 3) for k, v in prefs(state).items()},
        "balance": {k: int(v) for k, v in (bal.get("minutes") or {}).items()}
        if isinstance(bal.get("minutes"), dict) else {},
        "last_tag": str(bal.get("last") or ""),
        "said": said(state),
    }


__all__ = [
    "STORE_KEY", "ACTIVITIES", "Activity", "Ctx", "Decision", "PERIODS",
    "PERIOD_LABEL", "SCHOOL_WORDS", "period_of", "activity_of", "threads",
    "wishes", "prefs", "pref", "balance", "hard_gate", "candidates",
    "validate_activity", "decide", "compose", "settle", "ensure_wishes", "view",
    "said", "record_said", "said_today",
]
