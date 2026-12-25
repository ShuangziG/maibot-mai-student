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

import math
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

try:
    from ..sim import hobby_voice as _hobby_voice
    from ..sim import student_flavor as _student_flavor
except ImportError:  # 单测把 core/sim 各自放进路径
    try:
        from sim import hobby_voice as _hobby_voice
        from sim import student_flavor as _student_flavor
    except ImportError:
        _hobby_voice = None
        _student_flavor = None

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
    "弹吉他": "落在墙角的那把吉他",
    "摄影": "还没导出来的那组照片",
    "拼乐高": "拼到一半的乐高",
    "织围巾": "织了半截的围巾",
    "烘焙": "收藏夹里想试的配方",
    "练字": "那页还没临完的字帖",
    "剪视频": "工程文件里没剪完的片段",
    "写诗": "便签本上涂涂改改的那首诗",
    "打游戏": "没推完的那一关",
}
#: 不同手艺各自的动作。拼装类按真实用时推进，不靠事件次数跳关。
HOBBY_STEPS: Dict[str, Tuple[str, ...]] = {
    "拼模型": ("把板件和说明书摊了一桌，对着编号剪下几片零件，修掉水口才扣上",
             "接着把几块零件打磨齐，胶水味呛得人直皱眉，进度比想象中慢",
             "拿镊子贴细小水贴，手一抖贴歪了，又掀起来重来",
             "把机身的两片合上，夹子夹了一排等它干，旁边还躺着半板没剪的零件"),
    "拼乐高": ("按说明书码零件，第一步就发现少拿了一个色号，只好翻盒子",
             "底层拼得挺顺，到装屋顶那会儿才发现前后弄反了"),
    "画画": ("铺开画纸先勾轮廓，橡皮屑掉了一桌", "给昨天没涂完的地方补色，调色盘越搅越花"),
    "写手账": ("把票根剪下来贴进本里，胶棒弄多了，纸页都发皱",),
    "织围巾": ("织了几行又拆了几行，毛线在腿上团成一团",),
    "烘焙": ("照着配方称材料，面糊倒进模具时溅了一点在台面上",),
    "练字": ("铺平纸慢慢临了半页，手腕有点酸，字倒比昨天稳了",),
    "养小盆栽": ("把花盆转过来擦叶子，顺手掐掉两片发黄的",),
    "写小代码": ("盯着编辑器把一个报错改掉，跑起来又冒出第二个",),
    "做饭": ("把食材切好下锅，油星溅起来，赶紧往后躲了一步",),
    "弹吉他": ("抱着吉他换了两个和弦，指尖按得生疼，还是把那段又弹了一遍",),
    "摄影": ("整理前几天拍的照片，同一张调了三遍色还是选了原图",),
    "剪视频": ("把素材拖进时间线，卡在转场那几帧反复往回拉",),
    "看小说": ("翻到上次夹书签那页，又往前多看了一章",),
    "看番": ("端着水杯补了一集，片尾曲都放完了才想起来水没喝",),
    "看美剧": ("补了一集，字幕跑得飞快，有一句倒回去听了两遍",),
    "看科普视频": ("把收藏很久的长视频点开，边看边在备忘录记了两行",),
    "打篮球": ("换了鞋下楼，投一会儿篮又和三两熟人打了半场",),
    "跑步": ("换好鞋出去跑了一段，回来头发都汗湿了",),
    "打羽毛球": ("拎着拍子去馆里，打了两局胳膊就抬不起来了",),
    "打乒乓": ("下了课就去球台边占位置，打得胳膊不酸了才想起来回去",),
    "打游戏": ("本来想着再打一局就停，结果那关又灭了，队友还在麦里笑",),
    "写诗": ("在便签本上划掉两行，剩下的那句读了三遍，没舍得划",),
    "刷短视频": ("本来只想看几分钟，手指一划，再抬头外面都黑了",),
    "听歌": ("耳机戴了半天，发现循环的还是那几首老歌，跟着哼跑调了",),
    "看地图": ("把地图放大到熟悉的那条路，又顺着海边一路看了好远",),
    "看历史书": ("翻到折角那页，把人名对了好几遍还是有点乱，先往下看再说",),
    "看新闻": ("刷完标题又点进去看了几篇，顺手和同学在群里争论起来",),
    "折纸": ("对着折痕一点点压平，折到翅膀才偏了一点，懒得拆了",),
    "琢磨难题": ("把想到的思路写了个开头，又划掉换一条，纸边上全是半截算式",),
    "写手账": ("翻出胶带贴了两张拍立得，字写歪了，拿小贴纸盖住一半",),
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
    # 三学段与所在地点只影响可选活动，不是学习制度。默认保持旧的高中口径。
    stage: str = "senior"
    difficulty: str = "normal"
    environment: str = "home"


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
    interest: str = ""
    target_minutes: int = 0
    # 本次动手的上下文只供旁白使用，不参与进度计算。
    duration_minutes: int = 0
    segment_count: int = 0
    stage: str = "senior"
    environment: str = "home"    # home / campus / dorm：同一件爱好，在宿舍和家里的说法不同
    # 这件作品最近已经说过的现场，换一句，别让同一个动作连着重播。
    recent_lines: Tuple[str, ...] = ()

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


def _interest_fit(state: Any, activity: Activity, chosen: Any = None) -> Tuple[float, str]:
    """兴趣契合：在喜欢的那几件事里换着来，别把第一名焊死在每晚。

    chosen 由本次决策显式传入，不再写到全局共享的 Activity 对象上（避免残留污染下一轮）。
    """
    if activity.tag != "hobby":
        return 0.0, ""
    try:
        top = getattr(getattr(state, "self_state", None), "top_interests", lambda n: [])(5) or []
    except Exception:  # noqa: BLE001
        top = []
    if not top:
        return 0.0, ""
    pair = chosen if chosen else top[0]
    try:
        name, strength = str(pair[0]), float(pair[1])
    except (TypeError, ValueError, IndexError):
        name, strength = str(top[0][0]), float(top[0][1])
    return 0.40 * min(1.0, strength), name


def _choose_interest(state: Any, r: Optional[random.Random]) -> Tuple[str, float]:
    """在真实的几门兴趣里按热度抽；没有 rng 的纯打分调用仍取第一名。"""
    try:
        top = getattr(getattr(state, "self_state", None), "top_interests", lambda n: [])(5) or []
    except Exception:  # noqa: BLE001
        top = []
    if not top:
        return "", 0.0
    if r is None or len(top) == 1:
        return str(top[0][0]), float(top[0][1])
    weights = [max(0.05, float(v)) ** 1.6 for _, v in top]
    pick = r.choices(range(len(top)), weights=weights, k=1)[0]
    return str(top[pick][0]), float(top[pick][1])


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


def _thread_bonus(state: Any, ctx: Ctx, tag: str, title: str = "") -> Tuple[float, Dict[str, Any]]:
    """接续加权：有没做完的念头就优先接上，隔得越近越想接。"""
    best: Dict[str, Any] = {}
    best_score = 0.0
    for row in threads(state):
        if str(row.get("status") or "") != "active" or str(row.get("tag") or "") != tag:
            continue
        if tag == "hobby" and title and str(row.get("title") or "") != title:
            continue
        score = 0.30
        if row.get("interrupted"):
            score += 0.25
        last = str(row.get("last") or "")
        try:
            gap = (date.fromisoformat(ctx.day[:10]) - date.fromisoformat(last[:10])).days
        except (TypeError, ValueError):
            gap = 1
        score += 0.20 if gap <= 1 else (0.08 if gap <= 3 else (-0.10 if gap <= 9 else -0.26))
        score += 0.20 * float(row.get("progress") or 0.0)
        if score > best_score:
            best_score, best = score, row
    return best_score, best


def candidates(state: Any, ctx: Ctx) -> List[Tuple[Activity, float, str, Dict[str, Any]]]:
    """给出此刻可做的事，按分数排好。返回 (活动, 分数, 理由, 线程)。"""
    n = _needs(state)
    chosen = getattr(ctx, "_hobby_interest", None)
    out: List[Tuple[Activity, float, str, Dict[str, Any]]] = []
    for activity in ACTIVITIES:
        if ctx.period not in activity.periods:
            continue
        if ctx.minutes < activity.min_minutes:
            continue
        if not _energy_ok(activity, n):
            continue
        if activity.tag == "chores" and ctx.stage != "senior" and ctx.environment != "home":
            continue
        if pref(state, activity.tag) < PREF_FLOOR:
            continue                      # 做腻了/做完更难受的，整类出局
        score = 0.50 + pref(state, activity.tag) * 0.55
        fit = _state_fit(activity, n)
        score += fit
        score += 0.12 * (float(activity.weight) - 0.80)
        if activity.tag == "study" and ctx.stage == "college":
            # 大学的自由时间留给社团、朋友、爱好和发呆；功课在课堂、图书馆和考前。
            # 这里是自由时间，不再给「补完体育作业」这类中学模板留候选。
            continue
        if activity.tag == "study" and ctx.stage != "senior":
            # 低压力初中没有老师盯着补作业；主动想学仍可选，但不该成为默认。
            if ctx.difficulty == "easy":
                score -= 0.25
            elif ctx.difficulty == "normal":
                score -= 0.08
        bonus, interest = _interest_fit(state, activity, chosen)
        score += bonus
        penalty = _balance_penalty(state, ctx, activity.tag)
        score -= penalty
        desired_title = THREAD_TITLE.get(interest, THREAD_TITLE_FALLBACK) if activity.tag == "hobby" else ""
        thread_score, thread = _thread_bonus(state, ctx, activity.tag, desired_title)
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

def _thread_title_for(state: Any, activity: Activity, r: random.Random,
                      interest: str = "") -> str:
    if activity.tag == "hobby":
        bonus_name = str(interest or _interest_fit(state, activity)[1])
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
    """生成线程 ID：用账本里单调递增的序号，不因完成删行导致尾号回退撞号。"""
    store = _store(state)
    try:
        seq = max(0, int(store.get("thread_seq") or 0))
    except (TypeError, ValueError, OverflowError):
        seq = 0
    day_compact = _day_text(ctx.day).replace("-", "")
    existing = {str(row.get("id") or "") for row in threads(state)}
    seq += 1
    tid = "%s-%s-%d" % (tag, day_compact, seq)
    while tid in existing:
        seq += 1
        tid = "%s-%s-%d" % (tag, day_compact, seq)
    store["thread_seq"] = seq
    return tid


def _news_target_cap(title: str, interest: str = "") -> int:
    """看新闻是随手刷一刷，不该按大件手工活估成好几个小时。"""
    if interest == "看新闻" or "新闻" in str(title or ""):
        return 50
    return 0


def _target_minutes(title: str, r: random.Random, interest: str = "") -> int:
    """一件事从头弄到尾大概要多少分钟。模型不是三句话就能拼完的。"""
    if _news_target_cap(title, interest):
        return 30 + r.randrange(0, 5) * 5
    if "模型" in title:
        return 840 + r.randrange(0, 10) * 30
    if any(k in title for k in ("那一张", "那页", "围巾", "手帐")):
        return 300 + r.randrange(0, 5) * 30
    if any(k in title for k in ("代码", "视频", "照片", "小程序")):
        return 480 + r.randrange(0, 6) * 45
    return 360 + r.randrange(0, 6) * 30


def _study_target_minutes(title: str, r: random.Random) -> int:
    """补一套没做完的题：按 180–240 分钟估总时长，跟段均时长对得上。"""
    return 180 + r.randrange(0, 3) * 30


def _progress_step(activity: Activity, ctx: Ctx, r: random.Random,
                   *, target_minutes: int = 0) -> float:
    """按真正坐下来的分钟数推。忙活四十五分钟只是一小步，不靠事件次数跳关。"""
    target = int(target_minutes or 0)
    if target <= 0:
        target = (_study_target_minutes("", r) if activity.tag == "study"
                  else _target_minutes(THREAD_TITLE.get("拼模型", ""), r))
    efficiency = 0.78 + 0.30 * r.random()
    return round(max(0.0, min(1.0, float(max(0, int(ctx.minutes))) * efficiency / target)), 4)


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

    ctx._hobby_interest = _choose_interest(state, r)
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
            recent = thread.get("recent_lines") or ()
            if not recent and thread.get("last_line"):
                recent = (thread.get("last_line"),)
            decision.recent_lines = tuple(str(line) for line in recent if isinstance(line, str) and line.strip())
        else:
            decision.thread_id = _new_thread_id(state, ctx, activity.tag)
            decision.title = THREAD_TITLE.get(str(ctx._hobby_interest[0]), THREAD_TITLE_FALLBACK) if activity.tag == "hobby" and ctx._hobby_interest and ctx._hobby_interest[0] else _thread_title_for(state, activity, r)
            decision.progress = 0.0
            if activity.tag == "hobby":
                decision.interest = str(ctx._hobby_interest[0] if ctx._hobby_interest else "")
                decision.target_minutes = _target_minutes(decision.title, r, decision.interest)
            elif activity.tag == "study":
                decision.target_minutes = _study_target_minutes(decision.title, r)
        if activity.tag in ("hobby", "study") and not decision.target_minutes:
            # 旧存档（含 study 原先不存 target_minutes 的情况）在这里补齐
            thread_interest = str((thread or {}).get("interest") or decision.interest or "")
            fallback_target = (_target_minutes(decision.title, r, thread_interest)
                               if activity.tag == "hobby"
                               else _study_target_minutes(decision.title, r))
            decision.target_minutes = int((thread or {}).get("target_minutes") or fallback_target)
            if activity.tag == "hobby":
                decision.interest = thread_interest
        if activity.tag == "hobby" and thread:
            cap = _news_target_cap(decision.title, decision.interest)
            if cap and decision.target_minutes > cap:
                # 旧存档把「看新闻」按通用大件估成了五六个小时：压回正常时长，已投入的折算成新进度
                old_target = int(decision.target_minutes)
                decision.target_minutes = cap
                decision.progress = min(0.99, round(float(decision.progress) * old_target / cap, 4))
        step = _progress_step(activity, ctx, r, target_minutes=decision.target_minutes)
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
    decision.duration_minutes = max(0, int(ctx.minutes))
    decision.segment_count = int((thread or {}).get("segments") or 0) + 1
    decision.stage = ctx.stage
    decision.environment = ctx.environment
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
    if decision.tag == "hobby":
        return _hobby_line(decision, r)
    if decision.completed:
        return _line("done", decision.title, r)
    if decision.interrupted:
        return _line("break", decision.title, r)
    return _line(decision.tag if decision.tag in THREAD_LINES else "hobby", decision.title, r)


def _hobby_body(line: str, interrupted: bool) -> str:
    """中断开场白只是临时加在前面的时间感；换个前缀不算换了现场。"""
    text = str(line or "").strip()
    if interrupted and "，" in text:
        return text.split("，", 1)[1].strip()
    return text


def _hobby_site_ok(line: str, environment: str) -> bool:
    """在大学校园/宿舍里挑通用句时，避开明显只属于居家客厅的场面。"""
    if environment not in ("campus", "dorm", "school"):
        return True
    home_only = ("沙发", "被窝", "床头", "客厅", "厨房", "冰箱", "妈妈", "母亲",
                 "家里人", "催我洗澡", "关大灯", "回到家", "放学回来")
    return not any(word in line for word in home_only)


def _hobby_line(decision: Decision, r: random.Random) -> str:
    """手艺活按自己的名字和实际进度说话；不把别的爱好都写成拼塑料零件。"""
    title = decision.title or THREAD_TITLE_FALLBACK
    composer = getattr(_hobby_voice, "compose_hobby_line", None) if _hobby_voice is not None else None
    if composer is not None:
        try:
            start_variant = int(r.randrange(7))
            already = {str(line).strip() for line in decision.recent_lines if str(line).strip()}
            prior_bodies = {_hobby_body(line, bool(decision.interrupted)) for line in already}
            environment = str(getattr(decision, "environment", "home") or "home")
            first = ""
            first_any = ""
            for offset in range(7):
                line = composer(
                    decision.interest or title, title=title,
                    progress=float(decision.progress), minutes=int(decision.duration_minutes),
                    interrupted=bool(decision.interrupted), completed=bool(decision.completed),
                    variant=(start_variant + offset) % 7,
                    segment=max(0, int(decision.segment_count) - 1),
                    stage=str(decision.stage or "senior"),
                )
                if line and str(line).strip():
                    line = str(line).strip()
                    if not first_any:
                        first_any = line
                    if not _hobby_site_ok(line, environment):
                        continue
                    if not first:
                        first = line
                    if line in already:
                        continue
                    if decision.interrupted and _hobby_body(line, True) in prior_bodies:
                        continue
                    return line
            if first:
                return first
            if first_any:
                return first_any
        except (TypeError, ValueError, KeyError):
            pass
    if decision.completed:
        return str(r.choice(("给{t}收了最后一道尾，手边还留着一小堆碎屑，我拿纸拢了拢才起身",
                            "把{t}摆回原位，我又伸手挪正了一点，这才去洗手"))).format(t=title)
    if decision.interrupted:
        return str(r.choice(("{t}才刚起了个头，时间就到了，只好原样收好等下次",
                            "忙了会儿{t}就得停，手上还沾着东西，先去洗了个手"))).format(t=title)
    interest = decision.interest or ""
    pool = HOBBY_STEPS.get(interest, ())
    if pool:
        p = float(decision.progress)
        idx = min(len(pool) - 1, int(p * len(pool) * 0.999))
        return str(pool[idx])
    return str(r.choice(("接着捣鼓{t}，中途停了两回，总算顺了一点",
                        "把{t}拿出来又琢磨了一会儿，没急着收尾"))).format(t=title)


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
                "interest": decision.interest or decision.title,
                "target_minutes": int(decision.target_minutes or 0),
            }
            rows.append(found)
        found["progress"] = round(float(decision.progress), 3)
        found["target_minutes"] = int(decision.target_minutes or found.get("target_minutes") or 0)
        found["segments"] = int(found.get("segments") or 0) + 1
        found["minutes"] = int(found.get("minutes") or 0) + max(0, int(ctx.minutes))
        found["last"] = _day_text(ctx.day)
        found["interrupted"] = bool(decision.interrupted)
        found["enjoy"] = round(_enjoyment(state, decision, ctx), 3)
        found["next_action"] = decision.next_action
        if decision.action:
            # 只记最近几段真的写过的现场；重启后也能接着避开，不把整段长文塞进账本。
            prior = found.get("recent_lines")
            prior = [str(line) for line in prior if isinstance(line, str) and line.strip()] if isinstance(prior, list) else []
            line = str(decision.action).strip()
            if line and (not prior or prior[-1] != line):
                prior.append(line[:240])
            found["recent_lines"] = prior[-8:]
            found["last_line"] = line[:240]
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
    thread_id = str(decision.thread_id or "")
    for row in rows:
        same = ((thread_id and str(row.get("thread_id") or "") == thread_id)
                or (str(row.get("tag") or "") == decision.tag
                    and (not thread_id or not row.get("thread_id"))))
        if (same and str(row.get("status") or "") in ("todo", "now", "dragging")):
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


def ensure_wishes(state: Any, day: Any, r: Optional[random.Random] = None) -> List[Dict[str, Any]]:
    """今天的念头清单：每天只生成一次，之后由决定去勾。

    清单不是计划表——它只是「她今天脑子里转着的几件事」，明天会重写。
    r 保留兼容旧签名（函数结果只取决于账本和日期，与随机数无关）。
    """
    key = _day_text(day)
    rows = wishes(state)
    if not (rows and str(rows[0].get("day") or "") == key):
        fresh: List[Dict[str, Any]] = []
        active_ids = set()
        # 1) 没做完的念头：直接进清单（一件事只占一条）
        for row in threads(state):
            if str(row.get("status") or "") != "active" or len(fresh) >= KEEP_WISHES:
                continue
            tid = str(row.get("id") or "")
            active_ids.add(tid)
            fresh.append({
                "id": "wish-%s-%s" % (key, tid),
                "day": key, "tag": str(row.get("tag") or ""),
                "text": "接着弄「%s」" % str(row.get("title") or "那件事"),
                "status": "todo", "origin": "thread", "thread_id": tid,
                "note": "上次被打断" if row.get("interrupted") else "还没做完",
            })
        # 2) 昨天没勾掉的：拖着；同一件事今天已因未完成线程进清单的，合并成一条不再重复
        dragged_tids = {str(row.get("thread_id")) for row in rows
                        if str(row.get("status") or "") in ("todo", "now") and row.get("thread_id")}
        dragged_texts = {str(row.get("text") or "") for row in rows
                         if str(row.get("status") or "") in ("todo", "now")}
        for item in fresh:
            if str(item.get("thread_id") or "") in dragged_tids or str(item.get("text") or "") in dragged_texts:
                item["note"] = "昨天就说了，今天还是没动"
        seen_texts = {str(item.get("text") or "") for item in fresh}
        for row in rows:
            if str(row.get("status") or "") not in ("todo", "now") or len(fresh) >= KEEP_WISHES:
                continue
            # 心情驱动的社交念头每天按当下心情重算，不把昨天的「想找人说说话」当拖着的事项带过来
            if str(row.get("origin") or "") == "needs":
                continue
            tid = str(row.get("thread_id") or "")
            text = str(row.get("text") or "")
            if (tid and tid in active_ids) or text in seen_texts:
                continue
            seen_texts.add(text)
            fresh.append({
                "id": "wish-%s-drag-%d" % (key, len(fresh)),
                "day": key, "tag": str(row.get("tag") or ""),
                "text": text, "status": "dragging",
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

def thread_shares_today(state: Any, day: Any) -> Dict[str, str]:
    """今天已经主动提过/递过 planner 的线程分享：thread_id -> 阶段桶（near_done/interrupted）。"""
    row = said(state)
    if str(row.get("day") or "") != _day_text(day):
        return {}
    raw = row.get("thread_shares")
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if str(k)}


def mark_thread_shared(state: Any, thread_id: str, bucket: str, day: Any) -> None:
    """记一次某线程某阶段的分享已递出，避免同一进度反复戳 planner / 重复发同一句。"""
    tid = str(thread_id or "")
    if not tid:
        return
    store = _store(state)
    row = said(state)
    key = _day_text(day)
    if str(row.get("day") or "") != key:
        row = {"day": key, "count": 0, "last_at": "", "last_text": "", "last_why": ""}
    shares = row.get("thread_shares") if isinstance(row.get("thread_shares"), dict) else {}
    shares[tid] = str(bucket or "shared")
    row["thread_shares"] = shares
    store["said"] = row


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
        row.pop("thread_shares", None)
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

def _thread_pacing(row: Dict[str, Any]) -> Tuple[int, int]:
    """给界面算目标分钟数和预计总段数；段是坐下来的次数，只能按当前均时估算。"""
    target = max(0, int(row.get("target_minutes") or 0))
    if target <= 0:
        # 旧存档未存 target_minutes（尤其 study）也先给一个合理估算，不静默退回旧文案
        cap = _news_target_cap(str(row.get("title") or ""))
        tag = str(row.get("tag") or "")
        target = cap or (240 if tag == "study" else (360 if tag == "hobby" else 0))
    segs = max(0, int(row.get("segments") or 0))
    minutes = max(0, int(row.get("minutes") or 0))
    progress = max(0.0, min(1.0, float(row.get("progress") or 0.0)))
    est_total = 0
    if segs > 0 and target > 0:
        avg_seg = max(20.0, float(minutes) / segs)
        remain_min = target * max(0.0, 1.0 - progress) / 0.93
        est_total = segs + max(1, int(math.ceil(remain_min / avg_seg - 1e-6)))
    return target, est_total


def view(state: Any, day: Any) -> Dict[str, Any]:
    """WebUI 要的三块：正在过的那件事、今天的念头、偏好与平衡。

    先按 day 调一次 ensure_wishes：否则早晨还没进第一个自由时段时，WebUI 会把昨天的愿望
    连同「正在做」状态一起亮出来。
    """
    wish_rows = ensure_wishes(state, day)
    rows = threads(state)
    active = [row for row in rows if str(row.get("status") or "") == "active"]
    active.sort(key=lambda row: (-float(row.get("progress") or 0.0), str(row.get("last") or "")))
    current = active[0] if active else None
    target_minutes, est_segments = _thread_pacing(current) if current else (0, 0)
    bal = balance(state, day)
    return {
        "day": _day_text(day),
        "thread": {
            "id": str(current.get("id") or ""),
            "tag": str(current.get("tag") or ""),
            "title": str(current.get("title") or ""),
            "progress": round(float(current.get("progress") or 0.0), 3),
            "segments": int(current.get("segments") or 0),
            "est_segments": est_segments,
            "minutes": int(current.get("minutes") or 0),
            "target_minutes": target_minutes,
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
            for row in wish_rows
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
    "said", "record_said", "said_today", "thread_shares_today", "mark_thread_shared",
]
