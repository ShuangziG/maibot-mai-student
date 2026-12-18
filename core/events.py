# -*- coding: utf-8 -*-
"""事件生成核心：场景 × 慢变量 × 偏科 × 人格标签 × 制度压力 -> 0~2 条事件。

纯规则，不做 IO、不调 LLM、不写存档——只接受 (state, slot, subject, r) 然后返回
LifeEvent 列表。所有随机都从传入的 Random 取，所以同 seed 同 slot 结果一致。

分工边界：
- 课堂（强/弱/被拖堂/小测）、学业（作业/刷题/压力）、生活（饭堂/宿舍/热水/手机）在本文件；
- **人际事件不在这里生成**，由 sim/relations.py 负责；
- 生理数值的推进也不在这里，本文件只把「这件事该扣多少」写在 event.meta 里，
  由引擎（或 E2 的 physiology）去落地。

三个刻意的设计：

1. **权重是数据**：_ARCH 里每个事件原型带 base + mul(线性调制项) + effect + valence
   + weight，新增事件＝加一条数据，不动算法。
2. **饭堂好不好吃是独立随机量**：先摇 quality 再选措辞，quality 写进 meta 供 WebUI
   与回忆引用，不受其它任何量影响。
3. **近用避让换成确定性实现**：原型里用全局 RECENT 列表，这里改成读 state.recent
   里最近若干条事件的文本与 arch 标签——同样的状态必然得到同样的选择，且能落盘。
"""
from __future__ import annotations

import random
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import calendar as calendar_mod
from .clock import KIND_BREAK, KIND_CLASS, KIND_MEAL, KIND_REST, KIND_SLEEP, KIND_STUDY, Slot
from .models import LifeEvent, WorldState
from .rng import choice, jitter, weighted

# ---------------------------------------------------------------- 任课老师

#: 科目 -> (称呼, 严厉度)。严厉度只影响「拖堂/小测/被点名」的权重，
#: 与 NPC 关系网（sim/relations.py）无关：那是人对人的态度，这是课的性质。
TEACHERS: Dict[str, Tuple[str, float]] = {
    "语文": ("陈老师", 0.35),
    "数学": ("王老师", 0.88),
    "英语": ("李老师", 0.28),
    "物理": ("张老师", 0.62),
    "化学": ("赵老师", 0.50),
    "生物": ("孙老师", 0.30),
    "政治": ("周老师", 0.44),
    "历史": ("吴老师", 0.36),
    "地理": ("郑老师", 0.40),
    "体育": ("刘老师", 0.18),
    "音乐": ("何老师", 0.14),
    "美术": ("许老师", 0.16),
    "信息": ("马老师", 0.26),
}

#: 老师的习惯（拖堂这件事得有个说法）
_HABITS = ("拖堂", "拖堂", "突击提问", "占两分钟", "拖到铃响")

#: 拖堂专属的说法（「突击提问」配「厕所都没去成」就串味了）
_DRAG_HABITS = ("拖堂", "拖堂", "拖到铃响", "多讲了几分钟", "占了几分钟")

# ---------------------------------------------------------------- 场景

def scene_of(slot: Slot) -> str:
    """时段 -> 事件场景。睡眠时段不产事件。"""
    if slot.kind == KIND_CLASS:
        return "class"
    if slot.kind == KIND_STUDY:
        return "study"
    if slot.kind == KIND_MEAL:
        return "meal"
    if slot.kind == KIND_BREAK:
        return "break"
    if slot.kind == KIND_REST:
        # 午休和睡前/洗漱不是一回事：措辞池必须分开，否则「睡前睡过头被铃吵醒」
        return "nap" if slot.id == "nap" else "rest"
    if slot.kind == KIND_SLEEP:
        return "sleep"
    if slot.id == "wake":
        return "wake"
    return "free"


# ---------------------------------------------------------------- 事件原型（数据）

_ARCH: Dict[str, Dict[str, Any]] = {
    # ---- 课堂
    "class_strong": {
        "kind": "课堂",
        "base": 1.00,
        "mul": (("focus", 1.35, 0.35), ("fatigue", -0.75, 1.25), ("ability", 0.80, 0.62)),
        "templates": (
            "{t}课还行，{d}",
            "{t}课听明白了，{d}",
            "{t}老师讲的那一点我一下就懂了，{d}",
            "{t}课被{habit}了，不过{d}",
            "在{t}课上{d}",
        ),
        "details": (
            "答对了被夸了一句", "提前把练习做完了", "还帮后桌讲了一道",
            "脑子转得挺快", "被叫上黑板也没卡住", "自己先看懂了下一节",
        ),
        "effect": {"mood": 0.05, "focus": 0.035, "stress": -0.02, "ability": 0.004, "interest": 0.003},
        "valence": (0.10, 0.55),
        "weight": 1.0,
        "tags": ("课堂", "顺利"),
    },
    "class_banter": {
        "kind": "课堂",
        "base": 1.10,
        "mul": (("mood", 0.35, 0.80), ("fatigue", -0.25, 0.70)),
        "templates": (
            "{t}课上，{d}",
            "{t}课老师一转身，{d}",
            "快下{t}课的时候，{d}",
        ),
        "details": (
            "后排传下来一颗薄荷糖，我伸手没接住，糖滚到过道里，前面的人头都没低就捡走了",
            "老师问有没有人愿意试试，前排齐刷刷低头，后排有人举手，老师刚露出笑容，那人问厕所在哪边",
            "同桌把橡皮刻了个章，往我手背上盖了三下，盖出来像只瘸腿小猫，我俩研究了半节课也没找回原图",
            "窗台飞来一只鸽子，全班脑袋跟着它转，老师自己也回头看了一眼，说‘让它听完这一节’",
            "我在课本边角画了只打瞌睡的猫，同桌给它添了副眼镜，越看越像讲台上那位，吓得我赶紧拿袖子盖住",
            "后排的纸青蛙先跳进了粉笔盒，老师拿粉笔时愣了一下，后来全程用那根断粉笔写完了板书",
        ),
        "effect": {"mood": 0.035, "stress": -0.012, "focus": -0.005},
        "valence": (0.10, 0.45),
        "weight": 1.25,
        "tags": ("课堂", "走神", "乐子"),
    },
    "class_weak": {
        "kind": "课堂",
        "base": 0.95,
        "mul": (("focus", -1.30, 1.55), ("fatigue", 1.10, 0.35), ("ability", -1.10, 1.55), ("emotion", -0.35, 0.55)),
        "templates": (
            "{t}课没跟上，{d}",
            "{t}老师在讲什么，{d}",
            "一上{t}课就{d}",
            "{t}课低着头，{d}",
            "{t}课被{habit}了，{d}",
        ),
        "details": (
            "完全听不进去", "笔记只抄了一半", "一道题都不会", "在草稿纸上画了一堆圈",
            "咬着笔盖发呆", "假装在看书其实在走神", "脑子里全是别的事",
        ),
        "effect": {"mood": -0.055, "stress": 0.030, "focus": -0.030, "ability": -0.001, "emotion": -0.004},
        "valence": (-0.55, -0.20),
        "weight": 1.0,
        "tags": ("课堂", "跟不上"),
    },
    "class_drag": {
        "kind": "课堂",
        "base": 0.55,
        "habits": _DRAG_HABITS,
        "mul": (("harsh", 1.05, 0.45), ("fatigue", 0.55, 0.55), ("hunger", 0.40, 0.70)),
        "templates": (
            "{t}老师又{habit}了，{d}",
            "铃都响了，{t}老师还在讲，{d}",
            "{t}课{habit}五分钟，{d}",
        ),
        "details": (
            "下节课差点迟到", "课间只剩三分钟", "肚子已经开始叫了",
            "厕所都没去成", "水也没喝上", "整层楼都走空了才放人",
        ),
        "effect": {"mood": -0.030, "fatigue": 0.020, "stress": 0.015},
        "valence": (-0.45, -0.10),
        "weight": 0.8,
        "tags": ("课堂", "拖堂"),
    },
    "class_quiz": {
        "kind": "课堂",
        "base": 0.32,
        "mul": (("harsh", 0.85, 0.35), ("exam_near", 0.90, 0.85), ("stress", 0.45, 0.80)),
        "templates": (
            "{t}课突击小测，{d}",
            "{t}课发下来一张卷子，{d}",
            "{t}老师说随堂测一下，{d}",
        ),
        "details": (
            "有两道大题空着", "感觉还行，就是最后一道没把握", "手一直在抖",
            "旁边的人比我写得快", "前面填空就卡住了", "交卷的时候还剩半页",
        ),
        "effect": {"stress": 0.055, "mood": -0.030, "focus": 0.015},
        "valence": (-0.50, 0.05),
        "weight": 1.2,
        "tags": ("课堂", "小测", "考试"),
    },
    # ---- 学业
    "study_casual": {
        "kind": "学业",
        "base": 1.05,
        "mul": (("mood", 0.35, 0.75), ("stress", -0.25, 0.90)),
        "templates": ("{d}",),
        "details": (
            "自习课把作业翻出来，写了两行就开始给草稿纸边上的小人添表情",
            "和同桌比赛谁能把橡皮立在桌上更久，最后是被后排借尺子的打断的",
            "错题本翻了两页，发现上次夹在里面的糖纸还没扔，干脆顺手夹进新的一页",
            "作业还剩最后一道，我盯着它看了三分钟，最后决定先把笔袋拉链拉好",
            "在草稿本上画了一整排椅子，越画越像班里每个人，同桌凑过来一眼认出了班主任",
            "晚自习前十分钟把不会的题圈出来，后面挑着问了两道，合上本子就开始看窗外的树影",
        ),
        "effect": {"mood": 0.025, "stress": -0.018, "fatigue": 0.012},
        "valence": (0.02, 0.32),
        "weight": 1.05,
        "tags": ("学业", "自习", "松弛"),
    },
    "study_homework": {
        "kind": "学业",
        "base": 1.00,
        "mul": (("focus", 0.55, 0.60), ("fatigue", -0.35, 1.05)),
        "templates": (
            "作业写到一半，{d}",
            "摊开作业本，{d}",
            "在自习课上写作业，{d}",
            "{d}",
        ),
        "details": (
            "还有两科没动", "数学那套卷子只做了一半", "抄了两道后面答案",
            "错题本又没整理", "抄作业被后桌看见了", "写得手酸",
        ),
        "effect": {"stress": 0.020, "fatigue": 0.020, "ability": 0.002},
        "valence": (-0.35, -0.02),
        "weight": 1.0,
        "tags": ("学业", "作业"),
    },
    "study_grind": {
        "kind": "学业",
        "base": 0.78,
        "mul": (("interest", 0.90, 0.50), ("fatigue", -0.70, 1.30), ("ability", 0.50, 0.70)),
        "templates": (
            "{d}，{e}",
            "晚自习{d}，{e}",
            "{d}",
        ),
        "details": ("刷了两套题", "把错题重做了一遍", "背单词背到头疼", "啃了一道压轴题", "整理了一整页笔记"),
        "extra": ("脑子有点木", "手都写酸了", "感觉还行", "效率一般", "越做越烦"),
        "effect": {"fatigue": 0.045, "stress": 0.020, "ability": 0.006, "focus": -0.020},
        "valence": (-0.20, 0.30),
        "weight": 1.1,
        "tags": ("学业", "刷题"),
    },
    "study_pressure": {
        "kind": "学业",
        "base": 0.50,
        "mul": (("stress", 1.30, 0.40), ("exam_near", 1.20, 0.75), ("rank_worry", 0.35, 1.00), ("pressure", 0.60, 0.55)),
        "templates": (
            "{d}，{e}",
            "写着写着就想起{d}，{e}",
            "{d}",
        ),
        "details": (
            "看到月考排名了", "班主任在群里发了成绩", "妈打电话来问这次考得怎么样",
            "黑板角落写着倒计时", "听到隔壁班在说自己班的平均分",
        ),
        "extra": ("有点喘不上气", "坐了一节课没动", "心里堵得慌", "干脆不想了", "去洗了把脸"),
        "effect": {"stress": 0.060, "mood": -0.045, "focus": -0.030},
        "valence": (-0.65, -0.20),
        "weight": 1.3,
        "tags": ("学业", "压力", "考试"),
    },
    # ---- 生活
    "meal_canteen": {
        "kind": "生活",
        "base": 1.00,
        "mul": (("hunger", 1.20, 0.60), ("money_norm", 0.35, 0.75)),
        "templates": (
            "食堂{d}",
            "在食堂排队，{d}",
            "{d}",
        ),
        "details": (
            "红烧肉还行，米饭夹生", "土豆丝咸了", "西红柿炒蛋还行", "汤是温的",
            "鸡腿抢到了", "面条坨了", "青菜有点黄", "窗口只剩最后一个菜",
        ),
        "effect": {"hunger": -0.32, "mood": 0.004},
        "valence": (-0.30, 0.35),
        "weight": 0.8,
        "tags": ("生活", "饭堂"),
        "cost": 12.0,
    },
    "meal_light": {
        "kind": "生活",
        "base": 0.30,
        "mul": (("hunger", -0.55, 1.15), ("money_norm", -0.45, 0.95)),
        "templates": (
            "没去食堂，{d}",
            "懒得排队，{d}",
            "{d}",
        ),
        "details": ("啃了个面包", "泡了碗面", "在教室趴了一会儿", "喝了袋牛奶当饭", "去小卖部买了包饼干"),
        "effect": {"hunger": 0.10, "mood": -0.008, "money": -4.0},
        "valence": (-0.40, -0.05),
        "weight": 0.7,
        "tags": ("生活", "没好好吃饭"),
    },
    "life_free": {
        "kind": "生活",
        "base": 1.00,
        "mul": (("fatigue", 0.50, 0.55), ("mood", 0.40, 0.80)),
        "templates": (
            "课间{d}",
            "下课的时候{d}",
            "{d}",
        ),
        "details": (
            "趴在桌上眯了一会儿", "去小卖部买了包辣条", "在走廊上站了会儿",
            "跟人挤在窗边看操场", "去接了杯热水", "在楼道里被英语老师问了两句",
        ),
        "effect": {"mood": 0.008, "fatigue": -0.030, "focus": 0.020},
        "valence": (-0.10, 0.40),
        "weight": 0.6,
        "tags": ("生活", "课间"),
    },
    "life_phone": {
        "kind": "生活",
        "base": 0.45,
        "mul": (("fatigue", 0.55, 0.70), ("focus", -0.60, 1.10)),
        "templates": (
            "偷偷摸出手机，{d}",
            "{d}",
            "手机在兜里震了一下，{d}",
        ),
        "details": (
            "快没电了，充电宝也空了", "在被窝里刷了会儿视频", "在群里抢了个红包",
            "看了眼消息又塞回去了", "刷到一条特别无聊的视频还看完",
        ),
        "effect": {"mood": 0.006, "focus": -0.025, "fatigue": 0.010},
        "valence": (-0.05, 0.30),
        "weight": 0.6,
        "tags": ("生活", "手机"),
    },
    "life_dorm": {
        "kind": "生活",
        "base": 0.40,
        "mul": (("sleep_debt", 0.45, 0.75), ("health", -0.40, 1.10)),
        "templates": (
            "宿舍{d}",
            "{d}",
        ),
        "details": (
            "热水又没了", "洗澡排了半小时队", "室友打呼噜，翻来覆去",
            "被子该洗了", "水卡没钱了", "熄灯了还在卧谈",
        ),
        "effect": {"mood": -0.006, "fatigue": 0.015},
        "valence": (-0.35, 0.10),
        "weight": 0.7,
        "tags": ("生活", "宿舍"),
    },
    "life_nap": {
        "kind": "生活",
        "base": 0.70,
        "mul": (("fatigue", 0.80, 0.45), ("focus", -0.45, 1.05)),
        "templates": (
            "午休{d}",
            "{d}",
        ),
        "details": ("趴着睡了二十分钟", "没睡着，一直听旁边翻书", "睡过头被铃吵醒", "在桌上垫着书睡落枕了"),
        "effect": {"fatigue": -0.060, "focus": 0.045, "mood": 0.003},
        "valence": (-0.15, 0.30),
        "weight": 0.6,
        "tags": ("生活", "午休"),
    },
    "life_chill": {
        "kind": "生活",
        "base": 1.00,
        "mul": (("mood", 0.55, 0.75), ("stress", -0.40, 1.05)),
        "templates": (
            "{d}",
            "闲着也是闲着，{d}",
            "{d}，一天就过去一截",
        ),
        "details": (
            "睡到十点才起", "刷了一下午手机", "作业一点没动", "骑车出去转了一圈",
            "把房间收拾了一下", "看了半集综艺", "翻了半天练习册又合上了", "陪我妈去了趟超市",
        ),
        "effect": {"mood": 0.012, "stress": -0.030, "fatigue": -0.030},
        "valence": (-0.10, 0.45),
        "weight": 0.7,
        "tags": ("生活", "闲"),
    },
    "life_wake": {
        "kind": "生活",
        "base": 1.00,
        "mul": (("sleep_debt", 0.85, 0.45), ("fatigue", 0.50, 0.60)),
        "templates": (
            "{d}",
            "早上{d}",
        ),
        "details": (
            "闹钟响了三遍才起", "差点睡过头，牙都没刷就跑", "起床气一直没散",
            "在被子里赖了十分钟", "起来发现校服还没干",
        ),
        "effect": {"mood": -0.008, "fatigue": -0.020},
        "valence": (-0.35, 0.05),
        "weight": 0.6,
        "tags": ("生活", "起床"),
    },
}

#: 场景 -> 候选原型
_SCENE_ARCH: Dict[str, Tuple[str, ...]] = {
    "class": ("class_strong", "class_banter", "class_weak", "class_drag", "class_quiz"),
    "study": ("study_casual", "study_homework", "study_grind", "study_pressure"),
    "meal": ("meal_canteen", "meal_light"),
    "break": ("life_free", "life_phone"),
    "nap": ("life_nap", "life_phone"),
    "rest": ("life_dorm", "life_phone"),
    "free": ("life_chill", "life_phone", "life_dorm"),
    "wake": ("life_wake",),
    "sleep": (),
}

#: 各场景「这个时段没有事发生」的概率基线
_P_EVENT: Dict[str, float] = {
    "class": 0.42, "study": 0.40, "meal": 0.55, "break": 0.34,
    "nap": 0.30, "rest": 0.26, "free": 0.36, "wake": 0.22, "sleep": 0.0,
}

#: 同一时段再挤进第二条事件的概率（课堂小测 + 被拖堂这种）
_P_SECOND: Dict[str, float] = {
    "class": 0.14, "study": 0.12, "meal": 0.10, "break": 0.08,
    "nap": 0.06, "rest": 0.06, "free": 0.10, "wake": 0.0, "sleep": 0.0,
}

#: 人格标签 -> 事件原型权重倍率（数据）
_TAG_MUL: Dict[str, Dict[str, float]] = {
    "数学恐惧": {"class_weak": 1.90, "class_strong": 0.45, "class_quiz": 1.45},
    "偏科": {"study_pressure": 1.25, "class_weak": 1.15},
    "夜猫子": {"life_phone": 1.80, "life_nap": 1.30, "life_wake": 1.35},
    "卷王": {"study_grind": 1.75, "study_homework": 0.70, "life_chill": 0.60},
    "摆烂中": {"study_homework": 0.45, "study_grind": 0.40, "life_chill": 1.70, "class_strong": 0.70},
    "养生": {"life_phone": 0.45, "life_chill": 1.20, "meal_canteen": 1.20},
}

#: 只在特定科目上生效的标签
_TAG_SUBJECT_ONLY: Dict[str, Tuple[str, ...]] = {
    "数学恐惧": ("数学",),
}

#: 制度压力基底（按难度档，与引擎共用同一份数据）
_PRESSURE_BASE: Dict[str, float] = dict(calendar_mod.DIFFICULTY_PRESSURE)


# ---------------------------------------------------------------- 近用避让

_RECENT_WINDOW = 12     # 文本查重看最近多少条
_ARCH_WINDOW = 6        # 原型查重看最近多少条


def _recent(state: WorldState, window: int) -> List[dict]:
    recent = getattr(state, "recent", None) or []
    return [x for x in recent[-window:] if isinstance(x, dict)]


def _recent_texts(state: WorldState) -> set:
    return {str(x.get("text") or "") for x in _recent(state, _RECENT_WINDOW)}


def _recent_archs(state: WorldState) -> set:
    out = set()
    for row in _recent(state, _ARCH_WINDOW):
        for tag in row.get("tags") or ():
            text = str(tag or "")
            if text.startswith("arch:"):
                out.add(text[len("arch:"):])
    return out


# ---------------------------------------------------------------- 权重

def _context(state: WorldState, slot: Slot, subject: Optional[str], today: date) -> Dict[str, float]:
    """把状态摊平成一组 0..1 的调制量，供 _ARCH 的 mul 项线性组合。"""
    needs = state.needs
    vitae = state.vitae
    ability = float(vitae.ability.get(subject, 0.45)) if subject else 0.45
    interest = float(vitae.interest.get(subject, 0.45)) if subject else 0.45
    emotion = float(vitae.emotion.get(subject, 0.0)) if subject else 0.0

    days_left = calendar_mod.days_until_exam(state, today)
    exam_near = 0.0 if days_left is None else max(0.0, min(1.0, 1.0 - days_left / 14.0))
    pressure = 1.0 + _PRESSURE_BASE.get(str(state.meta.difficulty), 0.0)

    return {
        "focus": float(needs.focus),
        "fatigue": float(needs.fatigue),
        "stress": float(needs.stress),
        "mood": float(needs.mood),
        "hunger": float(needs.hunger),
        "health": float(needs.health),
        "sleep_debt": float(needs.sleep_debt),
        "money_norm": max(0.0, min(1.0, float(needs.money) / 600.0)),
        "ability": ability,
        "interest": interest,
        "emotion": max(0.0, min(1.0, (emotion + 1.0) / 2.0)),
        "harsh": float(TEACHERS.get(subject or "", ("", 0.35))[1]),
        "exam_near": exam_near,
        "rank_worry": 1.0 if int(getattr(state.rules, "last_rank", 0) or 0) > 0 else 0.0,
        "pressure": pressure,
        "minutes": float(slot.minutes),
    }


def _arch_weight(key: str, state: WorldState, subject: Optional[str], ctx: Dict[str, float]) -> float:
    spec = _ARCH[key]
    weight = float(spec["base"])
    for name, slope, intercept in spec.get("mul", ()):  # 线性调制项，数据驱动
        weight *= max(0.05, float(intercept) + float(slope) * float(ctx.get(name, 0.5)))
    for tag in state.self_state.tags:
        # 标签可能带后缀（「偏科·数学」「厌学·物理」，由 sim/evolution.py 生成），
        # 所以先整键匹配，再退到前缀——否则新长出来的偏科换不来任何权重。
        mul = _TAG_MUL.get(tag, {}).get(key)
        if mul is None:
            base = str(tag).split("·", 1)[0]
            mul = _TAG_MUL.get(base, {}).get(key)
        if mul is None:
            continue
        only = _TAG_SUBJECT_ONLY.get(tag) or _TAG_SUBJECT_ONLY.get(str(tag).split("·", 1)[0])
        if only and subject not in only:
            continue
        weight *= float(mul)
    # 低压档不是把烦恼藏起来，而是让日常的大头真的落在能喘气的事上：
    # 听不懂不拿来反复惩罚，基本的学习习惯与走神/乐子保留。
    if str(getattr(getattr(state, "meta", None), "difficulty", "")) == "easy":
        weight *= {"class_weak": 0.16, "class_drag": 0.30, "class_quiz": 0.06,
                   "study_pressure": 0.035, "study_homework": 0.45,
                   "study_grind": 0.50, "class_banter": 1.25, "study_casual": 1.30}.get(key, 1.0)
    if subject in ("体育", "音乐", "美术") and key in ("class_weak", "class_quiz"):
        weight *= 0.12
    if key in _recent_archs(state):  # 近用避让：刚说过的事先冷一冷
        weight *= 0.25
    return max(0.0, weight)


# ---------------------------------------------------------------- 文本

def _fill(template: str, subject: Optional[str], detail: str, extra: str, habit: str) -> str:
    slots = {
        "t": subject or "这节",
        "d": detail,
        "e": extra,
        "habit": habit,
    }
    try:
        return template.format(**slots)
    except (KeyError, IndexError, ValueError):
        return template


def _render(r: random.Random, spec: Dict[str, Any], subject: Optional[str], used: set) -> Tuple[str, str, str]:
    """选模板 + 细节，避开最近用过的确切文本。返回 (文本, 细节, 副细节)。"""
    templates = tuple(spec.get("templates") or ("{d}",))
    details = tuple(spec.get("details") or ("",))
    extras = tuple(spec.get("extra") or ("",))
    habit = choice(r, tuple(spec.get("habits") or _HABITS))

    pairs: List[Tuple[str, str, str]] = []
    for template in templates:
        for detail in details:
            for extra in (extras if extras else ("",)):
                text = _fill(template, subject, detail, extra, habit)
                # 同一件小事换个开头也不算新鲜；按整条细节避重。
                detail_seen = bool(detail) and any(detail in old for old in used)
                if text not in used and not detail_seen:
                    pairs.append((template, detail, extra))
    if not pairs:  # 池子被用光了，允许复读（但不会在同一时段内复读）
        for template in templates:
            for detail in details:
                for extra in (extras if extras else ("",)):
                    pairs.append((template, detail, extra))
    template, detail, extra = choice(r, pairs)
    return _fill(template, subject, detail, extra, habit), detail, extra


# ---------------------------------------------------------------- 抽样

def _event_probability(scene: str, state: WorldState) -> float:
    base = _P_EVENT.get(scene, 0.35)
    needs = state.needs
    # 状态差的时候更容易出事，状态好的时候更容易什么都没发生
    adjust = 1.0 + 0.45 * float(needs.stress) - 0.25 * (float(needs.focus) - 0.5)
    return max(0.05, min(0.95, base * adjust))


def _pick_arch(r: random.Random, scene: str, state: WorldState, subject: Optional[str],
               ctx: Dict[str, float], banned: set) -> Optional[str]:
    pairs = []
    for key in _SCENE_ARCH.get(scene, ()):
        if key in banned:
            continue
        weight = _arch_weight(key, state, subject, ctx)
        if weight > 0:
            pairs.append((key, weight))
    if not pairs:
        return None
    return weighted(r, pairs)


def _iso(now: Optional[datetime]) -> str:
    moment = now or datetime.now()
    return moment.replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- 对外接口

def generate(
    state: WorldState,
    slot: Slot,
    subject: Optional[str],
    r: random.Random,
    *,
    now: Optional[datetime] = None,
) -> List[LifeEvent]:
    """场景 × 慢变量 × 偏科 × 标签 × 制度压力 -> 0~2 条 LifeEvent（合同签名）。

    now 是可选补充：合同只给了 slot，但事件要带时间戳与「距考试几天」的判定，
    引擎会把当前时刻传进来；不传则用系统时间，行为仍然确定（只要调用时机一致）。
    """
    # 班会与大扫除不是学科课：这两节的内容由 sim/klass.py 按岗位产出（班长主持、
    # 全体分工擦窗扫地…）。这里让位，否则会生成一条「数学课上被老师提问」的荒谬事件。
    if str(subject or "") in ("班会", "大扫除"):
        return []

    # 自由时间（放学后、在家、周末、宿舍闲时）交给 sim/home_life.py：
    # 那里按「趋势 + 随机」只给一个方向，不锚节次也不锚科目。
    # 体制化模板在这里出场的话，走读生家里会冒出「晚自习」这种话。
    if str(getattr(slot, "kind", "")) == "free":
        return []

    # 纯过渡时段（走路、洗漱、睡前）没有故事：free 场景会从这里捞出
    # 「刷了一下午手机」这种与场景不符的句子。宁缺毋滥。
    if str(getattr(slot, "id", "")) in ("commute", "commute_home", "wash", "before_sleep"):
        return []

    today = (now or datetime.now()).date()

    # 不在学校的那一天：早饭/午饭/午睡/洗漱这些时段**不是**学校作息的一部分，
    # 不能套「食堂」「宿舍」「趴桌上睡」的说法。它们由生理层（吃饱、回血）与
    # sim/home_life.py（在家做什么）负责；正课/自习仍然放行（困难档周日返校夜）。
    kind = str(getattr(slot, "kind", ""))
    if kind not in (KIND_CLASS, KIND_STUDY):
        try:
            if not calendar_mod.is_school_day(today, state):
                return []
        except Exception:  # noqa: BLE001 - 校历取不到就按原逻辑走
            pass

    scene = scene_of(slot)
    if not _SCENE_ARCH.get(scene):
        return []

    ctx = _context(state, slot, subject, today)
    at = _iso(now)

    count = 0
    if r.random() < _event_probability(scene, state):
        count = 1
        if r.random() < _P_SECOND.get(scene, 0.0):
            count = 2

    used_texts = _recent_texts(state)
    used_archs: set = set()
    out: List[LifeEvent] = []

    for _ in range(count):
        key = _pick_arch(r, scene, state, subject, ctx, used_archs)
        if key is None:
            break
        spec = _ARCH[key]
        text, detail, extra = _render(r, spec, subject, used_texts)
        used_texts.add(text)
        used_archs.add(key)

        valence = jitter(r, float(spec["valence"][0]), float(spec["valence"][1]))
        valence = max(-1.0, min(1.0, valence + (float(state.needs.mood) - 0.5) * 0.30))

        meta: Dict[str, Any] = {"arch": key, "detail": detail}
        if extra:
            meta["extra"] = extra
        meta.update({k: float(v) for k, v in (spec.get("effect") or {}).items()})

        # 饭堂好不好吃：独立随机量，先摇再措辞，与其它任何量无关
        if key == "meal_canteen":
            quality = r.random()
            meta["canteen"] = {
                "when": slot.name,
                "quality": round(quality, 3),
                "note": text,
            }
            meta["money"] = -float(spec.get("cost", 10.0))
        elif key == "meal_light":
            meta["money"] = -4.0

        actors: List[str] = []
        if spec["kind"] == "课堂" and subject in TEACHERS:
            actors.append(TEACHERS[subject][0])

        tags = ["arch:" + key] + list(spec.get("tags") or ())
        if emo_tag := _subject_tag(state, subject):
            tags.append(emo_tag)

        out.append(
            LifeEvent(
                at=at,
                slot=slot.id,
                kind=str(spec["kind"]),
                subject=subject if spec["kind"] in ("课堂", "学业") else None,
                actors=actors,
                valence=round(valence, 3),
                text=text,
                tags=tags,
                meta=meta,
                weight=float(spec.get("weight", 1.0)),
            )
        )
    return out


def _subject_tag(state: WorldState, subject: Optional[str]) -> Optional[str]:
    """偏科标记：能力明显低于其它科时给事件打个记号，方便回忆与 WebUI 归类。"""
    if not subject:
        return None
    ability = float(state.vitae.ability.get(subject, 0.45))
    others = [float(v) for k, v in state.vitae.ability.items() if k != subject]
    if not others:
        return None
    avg = sum(others) / len(others)
    if ability <= avg - 0.20:
        return "弱科"
    if ability >= avg + 0.20:
        return "强科"
    return None


# ---------------------------------------------------------------- 标签闭环

def _count_recent(state: WorldState, text: str, window: int = 24) -> int:
    return sum(1 for row in _recent(state, window) if text in (row.get("tags") or ()))


def _math_fear(state: WorldState) -> bool:
    hits = 0
    for row in _recent(state, 24):
        if row.get("subject") != "数学":
            continue
        try:
            if float(row.get("valence") or 0.0) < -0.30:
                hits += 1
        except (TypeError, ValueError):
            continue
    return hits >= 3


def _ability_spread(state: WorldState) -> float:
    values = [float(v) for v in state.vitae.ability.values()]
    if not values:
        return 0.0
    return max(values) - min(values)


#: 标签闭环：事件累积 -> 长出人格标签 -> 反过来影响事件权重
_TAG_RULES: Tuple[Tuple[str, Callable[[WorldState], bool]], ...] = (
    ("数学恐惧", lambda s: _math_fear(s)),
    ("偏科", lambda s: _ability_spread(s) >= 0.28),
    ("夜猫子", lambda s: float(s.needs.sleep_debt) > 0.25),
    ("卷王", lambda s: _count_recent(s, "arch:study_grind") >= 4),
    ("摆烂中", lambda s: float(s.needs.stress) > 0.62 and float(s.needs.mood) < 0.42),
    ("养生", lambda s: float(s.needs.health) > 0.85 and float(s.needs.sleep_debt) < 0.10),
)


def update_tags(state: WorldState) -> List[str]:
    """按 _TAG_RULES 检查是否长出新人设标签，返回本次新增的标签。"""
    gained: List[str] = []
    for name, predicate in _TAG_RULES:
        if name in state.self_state.tags:
            continue
        try:
            hit = bool(predicate(state))
        except Exception:  # noqa: BLE001 - 标签判定绝不能让主流程挂掉
            hit = False
        if hit and state.self_state.add_tag(name):
            gained.append(name)
    return gained


__all__ = [
    "TEACHERS", "scene_of", "generate", "update_tags",
]
