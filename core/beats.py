# -*- coding: utf-8 -*-
"""启发式日程判定层：这一节「有没有事」，但**不说是什么事**。

分工写死在这里（本轮核心设计）：

- 本模块只做 **判定**：产出 0~2 个 Beat，回答「这节有事/没事、强度多大、方向正负、
  牵涉谁、可以顺着哪些线索写」。它**不写一句人话**；
- 具体「这节课到底发生了什么」交给 voice/narrative.py + LLM（丰富模式）；
- 所以 Beat 是 **壳**：cues 里塞的是原料（异常类型、她的读数、在场的人、这一节的性质），
  不是结论。同一份 cues 换一个模型、换一天，能写出完全不同的场景。

三条设计取舍，写在这里免得后人改坏：

1. **平淡是默认，异常是少数**。_P_ANOMALY 的基线按时段类型给（正课 0.30 上下），
   再被睡债/疲劳/压力/专注线性调制。测试里钉死了「低睡债时多数 needs_llm=False」，
   就是为了防止把它调成「每节都有戏」——那样 LLM 会天天编事故，人物就假了。
2. **强度与方向分离**。intensity 说「这节有多不平」，valence 说「朝哪边偏」。
   被老师叫起来答对（intensity 中等、valence 正）和答错（同强度、valence 负）是
   同一种「有事」，不该用同一个数表达。
3. **apply_to_state 只走小步**。单次 ≤0.03，且每个字段一轮累计有上限：真正的结算归
   sim/physiology.py，这里只负责「这节课让她的专注/情绪/疲劳偏了一点点」。
   两边都做大额扣减的话，一天下来数值会被扣两遍。

确定性：只用传入的 r（core.rng 的 Random），不碰全局 random，不用时间。
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .clock import KIND_BREAK, KIND_CLASS, KIND_FREE, KIND_MEAL, KIND_REST, KIND_SLEEP, KIND_STUDY, Slot
from .models import GENDER_MALE, SUBJECTS_ALL, WorldState, normalize_gender
from .rng import chance, jitter, weighted

try:  # 任课老师名字只有一个真源，在 event 层；这里只读不改
    from .events import TEACHERS as _TEACHERS
except Exception:  # pragma: no cover - 事件层被换掉时仍能跑
    _TEACHERS = {}

__all__ = [
    "Beat",
    "ANOMALY_NONE",
    "ANOMALIES",
    "JUDGE_MAX_BEATS",
    "CONTENT_KINDS",
    "judge",
    "has_content",
    "apply_to_state",
    "is_dull",
    "summarize",
]

# ---------------------------------------------------------------- 常量

ANOMALY_NONE = "none"

#: 合同给的异常类型。顺序即「越靠前越常见」的书写顺序，不参与抽签。
ANOMALIES: Tuple[str, ...] = (
    ANOMALY_NONE,
    "doze",             # 打瞌睡
    "lost_focus",       # 走神
    "burst_out",        # 忍不住笑出声 / 插话
    "phone",            # 摸手机
    "quiz",             # 随堂小测
    "teacher_talk",     # 被老师点名 / 课后约谈
    "humor_break",      # 搞笑担当把课堂气氛带跑
    "equipment_fail",   # 设备/投影/电脑出故障
    "group_work",       # 小组讨论 / 分工合作
    "sports_event",     # 跑操 / 体育课的集体活动
    "period_cramp",     # 生理期不适
    "low_blood_sugar",  # 没吃早饭 / 低血糖
)

JUDGE_MAX_BEATS = 2

#: 时段类型 -> 这一节「本来就有可能出事」的基线概率。
#: 睡觉不算事（不产 Beat）；正课与自习最多动静，吃饭与午休最少。
_P_ANOMALY: Dict[str, float] = {
    KIND_CLASS: 0.30,
    KIND_STUDY: 0.26,
    KIND_BREAK: 0.24,
    KIND_MEAL: 0.12,
    KIND_REST: 0.10,
    KIND_FREE: 0.20,
    KIND_SLEEP: 0.0,
}

#: 异常类型的先验权重（在候选集里再乘上下文倍率）。
#: 数值只表达「常见程度」，不表达严重程度——严重程度看下面 _SEVERITY。
_BASE_W: Dict[str, float] = {
    "doze": 1.6,
    "lost_focus": 2.2,
    "burst_out": 0.7,
    "phone": 0.8,
    "quiz": 0.7,
    "teacher_talk": 0.6,
    "humor_break": 0.9,
    "equipment_fail": 0.35,
    "group_work": 0.9,
    "sports_event": 0.7,
    "period_cramp": 0.30,
    "low_blood_sugar": 0.35,
}

#: 异常类型的「强度」区间：这些数字决定 intensity 的地板与天花板，
#: 也决定 apply_to_state 的扣分幅度（见 _EFFECT）。
_SEVERITY: Dict[str, Tuple[float, float]] = {
    "doze": (0.35, 0.75),
    "lost_focus": (0.20, 0.55),
    "burst_out": (0.35, 0.80),
    "phone": (0.35, 0.70),
    "quiz": (0.45, 0.90),
    "teacher_talk": (0.50, 0.95),
    "humor_break": (0.25, 0.65),
    "equipment_fail": (0.30, 0.70),
    "group_work": (0.20, 0.50),
    "sports_event": (0.25, 0.70),
    "period_cramp": (0.45, 0.85),
    "low_blood_sugar": (0.35, 0.75),
}

#: 异常类型的方向区间（情绪朝哪边偏）。正=往上走。
_VALENCE: Dict[str, Tuple[float, float]] = {
    "doze": (-0.45, -0.10),
    "lost_focus": (-0.35, -0.05),
    "burst_out": (-0.20, 0.35),
    "phone": (-0.30, 0.10),
    "quiz": (-0.55, 0.05),
    "teacher_talk": (-0.60, 0.25),
    "humor_break": (0.10, 0.50),
    "equipment_fail": (-0.30, 0.15),
    "group_work": (-0.10, 0.40),
    "sports_event": (-0.35, 0.45),
    "period_cramp": (-0.70, -0.25),
    "low_blood_sugar": (-0.55, -0.15),
}

#: 异常 -> 单次落地到 needs/vitae 的系数（乘 intensity；再被 _STEP_CAP 夹住）。
#: 只用小步：真正的结算在 sim/physiology.py，这里不许抢。
_EFFECT: Dict[str, Dict[str, float]] = {
    "doze": {"focus": -0.030, "fatigue": 0.014, "mood": -0.006},
    "lost_focus": {"focus": -0.026, "stress": 0.006},
    "burst_out": {"stress": 0.012, "mood": 0.008, "focus": -0.010},
    "phone": {"focus": -0.024, "mood": 0.006},
    "quiz": {"stress": 0.026, "focus": 0.008, "emotion": -0.020, "ability": 0.004},
    "teacher_talk": {"stress": 0.028, "mood": -0.014, "emotion": -0.026},
    "humor_break": {"mood": 0.014, "focus": -0.014, "stress": -0.008},
    "equipment_fail": {"focus": -0.018, "mood": -0.004},
    "group_work": {"mood": 0.010, "focus": 0.006, "emotion": 0.012},
    "sports_event": {"fatigue": 0.020, "mood": 0.010, "health": 0.004},
    "period_cramp": {"mood": -0.022, "stress": 0.016, "health": -0.010},
    "low_blood_sugar": {"focus": -0.020, "mood": -0.016, "fatigue": 0.012},
    "": {"focus": -0.004},   # 平淡那一节：只留一丝「上过课」的痕迹
}

#: 单次调用里，同一字段的累计改动上限（正负都算）。防止一次补算几十个 Beat
#: 把状态拖垮——那属于生理层与引擎的活。
_STEP_CAP = 0.03

#: 一轮总预算（绝对值之和）。超过就不再落，宁可少算也不重复扣。
_ROUND_CAP = 0.06

#: 时段性质（写进 cues，给叙事层定性用；叙事层不该自己从 slot.id 猜）。
_NATURE: Dict[str, str] = {
    "class": "正课",
    "study": "自习",
    "break": "课间",
    "meal": "吃饭",
    "rest": "休息",
    "free": "自由时间",
    "sleep": "睡觉",
}

#: 特殊时段 id -> 更具体的性质（合同里点名要区分的几种）。
_SPECIAL_NATURE: Dict[str, str] = {
    "break_big": "跑操",
    "exercise": "跑操",
    "morning_exercise": "早操",
    "morning_study": "早读",
    "evening_read": "晚读",
    "study_1": "晚自习",
    "study_2": "晚自习",
    "self_study": "自习",
    "cleaning_daily": "值日扫除",
    "prep": "预备铃",
    "nap": "午休",
    "dorm": "宿舍卧谈",
    "after_school": "放学后",
}

#: 只有这几类时段才有「这一节发生了什么」可言：正课、自习、课间/跑操、吃饭。
#: 其余时段（通勤、到校、洗漱、卧谈、睡前、自由、值日）叙事层只能挤出
#: 「时间过得比想得快」这种废话 —— 宁可不出壳，也不出没有信息量的一条。
CONTENT_KINDS: Tuple[str, ...] = (KIND_CLASS, KIND_STUDY, KIND_BREAK, KIND_MEAL)

#: 即使落在上面几类里，这些时段 id 也没有内容可写（预备铃、到校）。
_NO_CONTENT_IDS = frozenset({
    "arrive", "prep", "wake", "commute", "commute_home", "after_school",
    "evening_free", "afternoon_free", "home_evening", "return", "wash", "dorm",
    "before_sleep", "sleep", "sleep_late", "free_am", "free_pm", "free_evening",
    "free_night", "cleaning_daily",
})

#: 职务 -> 这种异常里「他会在场并做点什么」的倍率。
#: 只用来决定 cues.present 里有没有人、是谁；**不强制**每个事件都拉一个人出来。
_ROLE_AFFINITY: Dict[str, Tuple[str, ...]] = {
    "equipment_fail": ("网管",),
    "humor_break": ("搞笑担当",),
    "burst_out": ("搞笑担当",),
    "teacher_talk": ("班长", "学习委员"),
    "group_work": ("班长", "学习委员"),
    "quiz": ("科代表",),
    "sports_event": ("体育委员", "班长"),
    "cleaning_daily": ("生活委员",),
}

#: 允许被当作「名字」出现的角色词（事实守卫要放过这些非人名）。
GENERIC_ROLES: Tuple[str, ...] = (
    "班长", "副班长", "学习委员", "生活委员", "体育委员", "文娱委员", "劳动委员",
    "科代表", "课代表", "网管", "搞笑担当", "同学", "同桌", "后桌", "前桌",
    "班主任", "老师", "主任", "级长", "体委",
)


# ---------------------------------------------------------------- Beat

@dataclass(frozen=True)
class Beat:
    """一节时段上的「判定结果」。是壳，不是事件。

    frozen：判定结果一旦产出就不许被叙事层改写——LLM 只能写外面那层话，
    不能反过来把「强度/方向/涉及谁」改掉。
    """

    slot_id: str
    kind: str                      # 时段类型（class/study/break/...）
    subject: Optional[str]
    intensity: float               # 0..1 这一节有多「不平」
    valence: float                 # -1..1 情绪方向
    actors: List[str] = field(default_factory=list)   # 涉及谁（人名/称谓）
    cues: Dict[str, Any] = field(default_factory=dict)
    needs_llm: bool = False        # 有异常或明显情绪波动才为真

    # --- 便捷读取（叙事层与测试都用它，免得各自 getattr 猜字段）
    @property
    def anomaly(self) -> str:
        value = (self.cues or {}).get("anomaly")
        return value if isinstance(value, str) and value else ANOMALY_NONE

    @property
    def nature(self) -> str:
        value = (self.cues or {}).get("nature")
        return value if isinstance(value, str) and value else ""

    @property
    def slot_name(self) -> str:
        value = (self.cues or {}).get("slot_name")
        return value if isinstance(value, str) and value else self.slot_id

    def to_dict(self) -> dict:
        """给 WebUI / 排障用的纯 JSON 结构。"""
        return {
            "slot_id": self.slot_id,
            "kind": self.kind,
            "subject": self.subject,
            "intensity": round(float(self.intensity), 3),
            "valence": round(float(self.valence), 3),
            "actors": list(self.actors),
            "needs_llm": bool(self.needs_llm),
            "anomaly": self.anomaly,
            "cues": dict(self.cues or {}),
        }


# ---------------------------------------------------------------- 宽容取值

def _get(obj: Any, *path: str, default: Any = None) -> Any:
    """dataclass / dict / 脏数据都能取值，取不到给默认。"""
    cur = obj
    for key in path:
        if cur is None:
            return default
        if isinstance(cur, Mapping):
            cur = cur.get(key)
        else:
            cur = getattr(cur, key, None)
    return default if cur is None else cur


def _num(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return default if out != out else out          # NaN 兜底
    # （NaN != NaN 恒真，所以上面这一行就是 NaN 判定）


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, _num(value, lo)))


def _slot_id(slot: Any) -> str:
    value = _get(slot, "id", default="")
    return value if isinstance(value, str) else str(value or "")


def _slot_kind(slot: Any) -> str:
    value = _get(slot, "kind", default=KIND_FREE)
    return value if isinstance(value, str) and value else KIND_FREE


def _nature_of(slot: Any) -> str:
    sid = _slot_id(slot)
    if sid in _SPECIAL_NATURE:
        return _SPECIAL_NATURE[sid]
    kind = _slot_kind(slot)
    # 周一班会 / 周五大扫除由 timetable 把科目置为特殊值，这里认得出就给更准的性质
    return _NATURE.get(kind, "自由时间")


def _subject_nature(subject: Optional[str]) -> Optional[str]:
    """科目层面上的性质覆盖：班会 / 大扫除不是「正课」。"""
    if not subject:
        return None
    if subject in ("班会",):
        return "班会"
    if subject in ("大扫除", "扫除"):
        return "大扫除"
    return None


# ---------------------------------------------------------------- 上下文

def _context(state: Any, slot: Any, subject: Optional[str], today: date) -> Dict[str, float]:
    """把世界状态摊平成一组 0..1 的调制量。

    刻意只取「这一节会怎么被影响」的量：睡债/疲劳/专注/压力/情绪 + 该科的能力与兴趣。
    不读 memory / recent：判定要对「同一天重算」稳定，历史回看会破坏这一点
    （回看属于回忆库的活）。
    """
    needs = _get(state, "needs")
    vitae = _get(state, "vitae")
    ability = _num(_get(vitae, "ability", default={}).get(subject, 0.45), 0.45) if subject else 0.45
    interest = _num(_get(vitae, "interest", default={}).get(subject, 0.45), 0.45) if subject else 0.45
    emotion = _num(_get(vitae, "emotion", default={}).get(subject, 0.0), 0.0) if subject else 0.0
    return {
        "sleep_debt": _clamp(_get(needs, "sleep_debt", default=0.2), 0.0, 1.0),
        "fatigue": _clamp(_get(needs, "fatigue", default=0.3), 0.0, 1.0),
        "focus": _clamp(_get(needs, "focus", default=0.55), 0.0, 1.0),
        "stress": _clamp(_get(needs, "stress", default=0.3), 0.0, 1.0),
        "mood": _clamp(_get(needs, "mood", default=0.55), 0.0, 1.0),
        "health": _clamp(_get(needs, "health", default=0.9), 0.0, 1.0),
        "hunger": _clamp(_get(needs, "hunger", default=0.3), 0.0, 1.0),
        "ability": _clamp(ability, 0.0, 1.0),
        "interest": _clamp(interest, 0.0, 1.0),
        "emotion": _clamp(emotion, -1.0, 1.0),
        "harsh": _clamp(_teacher_of(subject)[1], 0.0, 1.0),
    }


def _teacher_of(subject: Optional[str]) -> Tuple[str, float]:
    """科目 -> (老师称呼, 严厉度)。认不出来给空老师 + 中等严厉度。"""
    if not subject:
        return "", 0.35
    row = _TEACHERS.get(subject)
    if isinstance(row, (tuple, list)) and len(row) >= 2:
        return str(row[0] or ""), _clamp(row[1], 0.0, 1.0)
    return "", 0.35


def _roster(state: Any) -> List[Any]:
    rows = _get(state, "klass", default=[])
    return [c for c in rows if c is not None] if isinstance(rows, (list, tuple)) else []


def _person(name: Any, role: Any, note: Any = "", closeness: Any = 0.0,
            gender: Any = "") -> Dict[str, Any]:
    return {
        "name": str(name or "").strip() or "同学",
        "role": str(role or "同学").strip() or "同学",
        "note": str(note or "").strip()[:40],
        "closeness": round(_clamp(closeness, 0.0, 1.0), 2),
        "gender": normalize_gender(gender),
    }


def _present(state: Any, anomaly: str, subject: Optional[str], r: random.Random) -> List[Dict[str, Any]]:
    """这一节在场、且可能真的参与的人（最多两人）。

    取法：先按异常类型找对口职务（网管的设备、搞笑担当的气氛、科代表的提问），
    找不到就退到「离我最近的班委」，再没有就空着——**不强制**每个事件都有别人。
    教室这个场景本身自带合理性：人都在场，只是没有戏份。
    """
    roster = _roster(state)
    if not roster:
        return []
    wanted = _ROLE_AFFINITY.get(anomaly, ())
    picked: List[Any] = []
    for role in wanted:
        for mate in roster:
            if mate is picked:
                continue
            mate_role = str(_get(mate, "role", default="") or "")
            mate_subject = str(_get(mate, "subject", default="") or "")
            if mate_role != role:
                continue
            if role == "科代表" and subject and mate_subject and mate_subject != subject:
                continue
            picked.append(mate)
            break
        if picked:
            break
    # 一半的概率再带一个「坐得近的人」：让叙事有第二种视角，但不是必须。
    # 她是女生，日常搭话的多是女同学：85% 从女生里挑。男同学不是不出场，
    # 只是不做那个「坐在旁边一起嘀咕」的人（见 sim/klass.py 的亲近上限）。
    if chance(r, 0.5):
        rest = [m for m in roster if m not in picked and str(_get(m, "role", default="")) == "同学"]
        if rest:
            girls = [m for m in rest
                     if normalize_gender(_get(m, "gender", default="")) != GENDER_MALE]
            pool = girls if (girls and chance(r, 0.85)) else rest
            picked.append(pool[r.randrange(len(pool))])
    out: List[Dict[str, Any]] = []
    for mate in picked[:2]:
        out.append(
            _person(
                _get(mate, "name", default=""),
                _get(mate, "role", default="同学"),
                _get(mate, "note", default=""),
                _get(mate, "closeness", default=0.3),
                _get(mate, "gender", default=""),
            )
        )
    return out


def _duty_names(state: Any, today: date) -> List[str]:
    """当天值日生。sim/klass.py 还没落地时用同一套「按学号轮」的规则自算，
    保证 21:40 的值日扫除不会因为别人的文件迟到而变成空场景。"""
    roster = _roster(state)
    if not roster:
        return []
    seat = max(1, len(roster))
    base = (today.toordinal() * 2) % seat
    names: List[str] = []
    for offset in (0, 1):
        idx = (base + offset) % seat
        name = str(_get(roster[idx], "name", default="") or "")
        if name and name not in names:
            names.append(name)
    return names


# ---------------------------------------------------------------- 抽签

def _p_anomaly(kind: str, ctx: Mapping[str, float]) -> float:
    """这一节出事的概率。基线 × 状态调制，夹在 0.03..0.88。

    调制项是线性的、可读的：缺觉、累、压着、专注差 → 更容易出事；
    专注好、身体好、这门课能力强且有兴趣 → 更不容易出事。
    （反过来调也可以写出更漂亮的公式，但读代码的人得能在十秒内算出来。）
    """
    base = _P_ANOMALY.get(kind, 0.20)
    p = base
    p += 0.34 * ctx["sleep_debt"]
    p += 0.22 * (ctx["fatigue"] - 0.30)
    p += 0.16 * (ctx["stress"] - 0.30)
    p -= 0.20 * (ctx["focus"] - 0.55)
    p -= 0.10 * (ctx["ability"] - 0.45)
    p -= 0.10 * (ctx["health"] - 0.90)
    return _clamp(p, 0.03, 0.88)


def _candidates(kind: str, subject: Optional[str], ctx: Mapping[str, float]) -> List[Tuple[str, float]]:
    """异常候选及其权重（上下文相关）。这是「什么样的人在哪一节会出什么事」的数据化。"""
    out: List[Tuple[str, float]] = []
    harsh = ctx["harsh"]

    def add(key: str, mul: float) -> None:
        w = _BASE_W.get(key, 0.0) * max(0.0, mul)
        if w > 0:
            out.append((key, w))

    if kind == KIND_CLASS:
        add("doze", 0.6 + 2.2 * ctx["sleep_debt"] + 1.6 * ctx["fatigue"] - 1.1 * ctx["focus"])
        add("lost_focus", 0.8 + 1.8 * (1.0 - ctx["focus"]) + 0.8 * ctx["stress"] - 0.8 * ctx["interest"])
        add("quiz", 0.5 + 2.0 * harsh + 1.6 * ctx["stress"])
        add("teacher_talk", 0.4 + 1.8 * harsh + 1.0 * ctx["ability"])
        add("burst_out", 0.5 + 1.4 * (1.0 - harsh) + 0.9 * ctx["mood"])
        add("humor_break", 0.5 + 1.6 * (1.0 - harsh) + 1.0 * ctx["mood"])
        add("equipment_fail", 0.4 + (1.6 if subject == "信息" else 0.0))
        add("group_work", 0.5 + 1.2 * (1.0 - harsh))
        add("low_blood_sugar", 0.3 + 1.2 * ctx["hunger"] - 0.6 * ctx["health"])
        add("period_cramp", 0.15 + 0.9 * (1.0 - ctx["health"]) + 0.5 * ctx["stress"])
    elif kind == KIND_STUDY:
        add("doze", 0.7 + 2.4 * ctx["sleep_debt"] + 1.8 * ctx["fatigue"])
        add("lost_focus", 1.0 + 1.8 * (1.0 - ctx["focus"]))
        add("phone", 0.5 + 1.6 * (1.0 - ctx["focus"]) - 1.0 * ctx["stress"])
        add("quiz", 0.3 + 1.2 * ctx["stress"])
        add("teacher_talk", 0.2 + 1.0 * harsh)
        add("low_blood_sugar", 0.3 + 1.2 * ctx["hunger"])
        add("group_work", 0.4)
    elif kind == KIND_BREAK:
        add("phone", 1.0 + 1.4 * (1.0 - ctx["focus"]))
        add("humor_break", 1.2 + 1.0 * ctx["mood"])
        add("sports_event", 0.8 + 0.5 * (1.0 - ctx["health"]))
        add("lost_focus", 0.5)
    elif kind == KIND_MEAL:
        add("low_blood_sugar", 0.4 + 0.8 * ctx["hunger"])
        add("phone", 0.8)
        add("humor_break", 0.5)
    elif kind == KIND_REST:
        add("doze", 1.0 + 1.4 * ctx["sleep_debt"])
        add("period_cramp", 0.3 + 0.8 * (1.0 - ctx["health"]))
        add("phone", 0.4)
    elif kind == KIND_FREE:
        add("phone", 1.0 + 1.2 * (1.0 - ctx["focus"]))
        add("lost_focus", 0.6)
        add("humor_break", 0.7)
        add("sports_event", 0.5)
    # 特殊时段覆盖：值日扫除 / 跑操有自己的戏
    return out


def has_content(slot: Any) -> bool:
    """这个时段值不值得有一条「发生了什么」。**叙事层的前置闸门**。

    判定层比叙事层更该负责这件事：一旦它给出一个 needs_llm=True 的壳，
    模型只能对着「通勤路上」硬编，编出来的第一句必然是「时间过得很快」。
    与其产一条没有信息量的事件，不如这一格什么都不发生。
    """
    sid = _slot_id(slot)
    if sid == "nap":
        # 午休不在 CONTENT_KINDS 里（kind=rest），但它有自己的戏：趴着睡、睡过头、
        # 听旁边翻书。跟 wash / dorm / before_sleep 那些「只是过渡」的休息槽不同。
        return True
    if _slot_kind(slot) not in CONTENT_KINDS:
        return False
    return sid not in _NO_CONTENT_IDS


def _special_anomaly(slot_id: str, subject: Optional[str]) -> Optional[str]:
    """合同里点名要区分、但「必发」的几节：跑操与值日不算异常，算固定节目。

    返回一个异常类型表示「这节固定会发生这类事」；None 表示走概率。
    这样跑操不会因为运气不好就整天不出现，值日扫除也不会凭空消失。
    """
    if slot_id in ("break_big", "exercise", "morning_exercise"):
        return "sports_event"
    if subject in ("班会",):
        return "teacher_talk"
    return None


def _intensity(anomaly: str, ctx: Mapping[str, float], r: random.Random) -> float:
    """强度：异常类型的地板/天花板 + 状态加成 + 一点抖动。"""
    lo, hi = _SEVERITY.get(anomaly, (0.2, 0.5))
    span = hi - lo
    base = lo + span * (0.35 + 0.45 * ctx["fatigue"] + 0.25 * ctx["sleep_debt"])
    base += 0.10 * (1.0 - ctx["focus"])
    base = _clamp(base, lo, hi)
    return _clamp(base + jitter(r, -span * 0.25, span * 0.25), lo, hi)


def _valence(anomaly: str, ctx: Mapping[str, float], r: random.Random) -> float:
    """方向：异常类型的方向区间 + 底色的情绪（心情好时同样的事没那么难受）。"""
    lo, hi = _VALENCE.get(anomaly, (-0.2, 0.2))
    base = jitter(r, lo, hi)
    base += (ctx["mood"] - 0.55) * 0.35
    base += ctx["emotion"] * 0.20
    return _clamp(base, -1.0, 1.0)


def _cues(state: Any, slot: Any, subject: Optional[str], anomaly: str,
          ctx: Mapping[str, float], present: Sequence[Mapping[str, Any]],
          nature: str, today: date) -> Dict[str, Any]:
    """给叙事层的原料。写「有什么」，不写「发生了什么」。

    这里每一行都是为了回答「模型凭什么能写出具体的一句」：
    - 她此刻的读数（睡债/疲劳/专注）→ 能写出「眼神飘」还是「撑着头」；
    - 在场的人（职务 + 一句人设）→ 能写出具体是谁把气氛带跑；
    - 这一节的性质（正课/自习/跑操/班会/值日扫除）→ 能写出对的动作；
    - 老师与严厉度 → 决定「这件事能不能过去」。
    """
    teacher, harsh = _teacher_of(subject)
    duty = _duty_names(state, today) if _slot_id(slot) == "cleaning_daily" else []
    return {
        "anomaly": anomaly,
        "nature": nature,
        "slot_id": _slot_id(slot),
        "slot_name": str(_get(slot, "name", default="") or _slot_id(slot)),
        "slot_start": str(_get(slot, "start", default="") or ""),
        "slot_end": str(_get(slot, "end", default="") or ""),
        "weekday": int(today.weekday()),
        "subject": subject or "",
        "teacher": teacher,
        "teacher_harsh": round(harsh, 2),
        # 她的读数（原始值，供模型挑词；不是让它报数）
        "needs": {
            "sleep_debt": round(ctx["sleep_debt"], 2),
            "fatigue": round(ctx["fatigue"], 2),
            "focus": round(ctx["focus"], 2),
            "stress": round(ctx["stress"], 2),
            "mood": round(ctx["mood"], 2),
            "hunger": round(ctx["hunger"], 2),
        },
        "vitae": {
            "ability": round(ctx["ability"], 2),
            "interest": round(ctx["interest"], 2),
            "emotion": round(ctx["emotion"], 2),
        },
        # 在场的人：可能空着。空着也是一种信息（这节只有她自己）
        "present": [dict(p) for p in present],
        "duty": duty,
        "tags": [str(t) for t in (_get(state, "self_state", "tags", default=[]) or [])][:4],
        # 允许写进句子的数字事实（默认没有；小测分数之类真要出现必须由这里授权）
        "facts": [],
    }


# ---------------------------------------------------------------- 对外：judge

def judge(state: Any, slot: Any, subject: Optional[str], r: random.Random,
          *, today: Optional[date] = None) -> List[Beat]:
    """这一节有没有事。**纯规则，不碰 LLM，不写 state。**

    返回值：
    - 0 个：睡觉时段（不产判定，也不该被叙述）；
    - 1 个：绝大多数时段的常态。needs_llm=False 表示「就是上了节课」，
      叙事层直接用模板句，不去敲模型；
    - 2 个：第一个有戏，且情绪波动足够大（或强度够高）时追加一个「情绪余波」壳。
      **不会**出现两条都 needs_llm=True 的喧闹时段：第二条永远是无异常的情绪壳，
      这样「一节两件事」不会变成「一节两场戏」。

    today 只是可选注入（值日轮换与星期几要用）；不传就用系统日期。
    随机会全部从 r 取：同一个 r 序列必然得到同一批 Beat。
    """
    if r is None:                      # 防御：合同要求注入 rng，真没给就退化成常量流
        r = random.Random(0)
    if not has_content(slot):
        return []
    kind = _slot_kind(slot)

    day = today or date.today()
    ctx = _context(state, slot, subject, day)
    sid = _slot_id(slot)
    nature = _subject_nature(subject) or _nature_of(slot)

    forced = _special_anomaly(sid, subject)
    roll = _p_anomaly(kind, ctx)
    anomaly = ANOMALY_NONE
    if forced is not None:
        anomaly = forced
    elif chance(r, roll):
        pairs = _candidates(kind, subject, ctx)
        if pairs:
            anomaly = weighted(r, pairs)

    if anomaly == ANOMALY_NONE:
        intensity = _clamp(0.05 + 0.12 * jitter(r, 0.0, 1.0), 0.05, 0.22)
        valence = _clamp((ctx["mood"] - 0.5) * 0.5 + jitter(r, -0.10, 0.10), -1.0, 1.0)
        present = []
        # 平淡但情绪明显：这一节没出事，她的心情却偏了一截 —— 值得让 LLM 写一句
        swing = abs(valence) >= 0.24 and kind in (KIND_CLASS, KIND_STUDY, KIND_BREAK)
        cues = _cues(state, slot, subject, ANOMALY_NONE, ctx, present, nature, day)
        cues["swing"] = bool(swing)
        beats = [Beat(sid, kind, subject, intensity, valence, [], cues, bool(swing))]
        if swing:
            beats.append(_echo(state, slot, subject, ctx, nature, day, r, first=True))
        return beats[:JUDGE_MAX_BEATS]

    present = _present(state, anomaly, subject, r)
    intensity = _intensity(anomaly, ctx, r)
    valence = _valence(anomaly, ctx, r)
    actors = [str(p.get("name")) for p in present if p.get("name")]
    teacher, _harsh = _teacher_of(subject)
    # 老师只在「老师真的会出面」的异常里出场：小测、点名、设备故障喊人。
    if teacher and anomaly in ("quiz", "teacher_talk", "equipment_fail") and teacher not in actors:
        actors.append(teacher)
    if not actors and anomaly == "teacher_talk" and nature in ("班会",):
        actors = ["班主任"]

    cues = _cues(state, slot, subject, anomaly, ctx, present, nature, day)
    if nature in ("班会", "大扫除"):
        cues["class_meeting"] = nature == "班会"
        cues["big_cleaning"] = nature == "大扫除"
    if sid == "cleaning_daily":
        cues["duty"] = _duty_names(state, day)

    beats = [Beat(sid, kind, subject, intensity, valence, actors, cues, True)]

    # 情绪余波：只有这一节真的够重（强度或方向明显）才追一条。
    # 第二条永远 needs_llm=False：它是「余味」，不需要模型再写一段故事。
    if intensity >= 0.55 or abs(valence) >= 0.45:
        beats.append(_echo(state, slot, subject, ctx, nature, day, r, first=False, valence=valence))
    return beats[:JUDGE_MAX_BEATS]


def _echo(state: Any, slot: Any, subject: Optional[str], ctx: Mapping[str, float],
          nature: str, day: date, r: random.Random, *, first: bool,
          valence: float = 0.0) -> Beat:
    """「情绪余波」壳：不指向任何异常，只记录这一节过后心里剩的那点东西。

    这样设计的原因：一天下来真正需要模型写故事的时刻是少数，但「她这节心情不对」
    是高频且廉价的信息。把它压成无异常的壳，既不让 LLM 每节都编事故，
    又保留了情绪连续性的入口。
    """
    drift = _clamp(valence * 0.6 + (ctx["mood"] - 0.5) * 0.4 + jitter(r, -0.12, 0.12), -1.0, 1.0)
    intensity = _clamp(0.18 + 0.30 * abs(drift) + (0.0 if first else 0.05), 0.10, 0.60)
    cues = _cues(state, slot, subject, ANOMALY_NONE, ctx, [], nature, day)
    cues["echo"] = True
    cues["swing"] = True
    return Beat(_slot_id(slot), _slot_kind(slot), subject, intensity, drift, [], cues, False)


# ---------------------------------------------------------------- 对外：落地

def _apply_one(state: Any, beat: Beat, budget: Dict[str, float]) -> float:
    """把一个 Beat 的小步影响落到 needs / vitae。返回这一步用掉的额度。**不许抛异常**。

    budget 是这一轮各字段已经用掉的额度：所有 Beat 共享同一份上限，
    所以「一节课两个 Beat」不会扣两次满额。
    """
    needs = _get(state, "needs")
    vitae = _get(state, "vitae")
    if needs is None:
        return 0.0
    anomaly = getattr(beat, "anomaly", ANOMALY_NONE)
    table = _EFFECT.get(anomaly) or _EFFECT[""]
    intensity = _clamp(getattr(beat, "intensity", 0.0), 0.0, 1.0)
    amount = max(0.15, intensity)          # 再轻的 Beat 也留一点痕迹
    used = 0.0

    for name, coef in table.items():
        delta = coef * amount
        if name in ("emotion", "ability", "interest"):
            used += _bump_map(vitae, name, getattr(beat, "subject", None), delta, budget)
            continue
        used += _bump_need(needs, name, delta, budget)

    # 情绪读数也走一小步：needs.mood 是「整体心情」，vitae.emotion 是「对这门课的情绪」
    mood_delta = _clamp(getattr(beat, "valence", 0.0) * 0.012, -0.012, 0.012)
    used += _bump_need(needs, "mood", mood_delta, budget)
    return used


def _bump_need(needs: Any, name: str, delta: float, budget: Dict[str, float]) -> float:
    """单字段小步 + 本字段额度。返回实际改动量（0 表示没动）。"""
    if not name or not hasattr(needs, name):
        return 0.0
    key = "n:" + name
    used = budget.get(key, 0.0)
    room = _STEP_CAP - used
    if room <= 0:
        return 0.0
    step = _clamp(delta, -room, room)
    if abs(step) < 1e-9:
        return 0.0
    cur = _num(getattr(needs, name, 0.0), 0.0)
    lo, hi = (0.0, 1.0)
    setattr(needs, name, round(_clamp(cur + step, lo, hi), 4))
    budget[key] = used + abs(step)
    return abs(step)


def _bump_map(vitae: Any, name: str, subject: Optional[str], delta: float,
              budget: Dict[str, float]) -> float:
    """按科目落 vitae（情绪/兴趣/能力）。没有科目或没这张表就跳过。"""
    table = _get(vitae, name)
    if not isinstance(table, dict) or not subject:
        return 0.0
    if subject not in table:
        table[subject] = 0.0 if name == "emotion" else 0.45
    key = "v:" + name + ":" + subject
    used = budget.get(key, 0.0)
    room = _STEP_CAP - used
    if room <= 0:
        return 0.0
    step = _clamp(delta, -room, room)
    if abs(step) < 1e-9:
        return 0.0
    lo, hi = (-1.0, 1.0) if name == "emotion" else (0.0, 1.0)
    cur = _num(table.get(subject, 0.0), 0.0)
    table[subject] = round(_clamp(cur + step, lo, hi), 4)
    budget[key] = used + abs(step)
    return abs(step)


def apply_to_state(state: Any, beats: Sequence[Beat]) -> None:
    """把一批 Beat 的小步影响落到 needs / vitae（合同签名，返回 None）。

    为什么这么小：真正的结算（吃饭、睡觉、跑操的体力消耗）在 sim/physiology.py。
    这里若也扣 0.1 量级，同一件事会被扣两遍，一天的数值就会失真。
    所以单条 ≤0.03、每轮每字段 ≤0.03、整轮总量 ≤0.06 —— 只做「偏了一点」。

    永不抛异常：判定层已经冒险了（可能拿到脏 state），落地层不许再炸一次。
    """
    budget: Dict[str, float] = {}
    total = 0.0
    try:
        items = list(beats or [])
    except TypeError:
        return
    for beat in items:
        if beat is None:
            continue
        # 一轮的额度用完就停，剩下的留给下一轮（宁可少算，不重复扣）
        if total >= _ROUND_CAP:
            return
        try:
            total += _apply_one(state, beat, budget)
        except Exception:  # noqa: BLE001 - 落地失败不影响引擎继续推进
            continue


# ---------------------------------------------------------------- 对外：小工具

def is_dull(beats: Sequence[Beat]) -> bool:
    """这一批 Beat 是不是「什么都没发生」。叙事层据此决定要不要走模板。"""
    if not beats:
        return True
    return not any(bool(getattr(b, "needs_llm", False)) for b in beats)


def summarize(beats: Sequence[Beat]) -> Dict[str, Any]:
    """给 WebUI / 日志的一行摘要（不含正文，正文归叙事层）。"""
    items = [b for b in beats or () if b is not None]
    return {
        "count": len(items),
        "needs_llm": sum(1 for b in items if getattr(b, "needs_llm", False)),
        "anomalies": [getattr(b, "anomaly", ANOMALY_NONE) for b in items],
        "intensity": round(sum(_clamp(getattr(b, "intensity", 0.0), 0.0, 1.0) for b in items), 3),
        "valence": round(sum(_clamp(getattr(b, "valence", 0.0), -1.0, 1.0) for b in items), 3),
    }
