# -*- coding: utf-8 -*-
"""sim/evolution.py —— 兴趣与偏科的演化层

职责（05-next-round-seams.md 的 sim/evolution.py 合同）：

    ensure(state, seed)                         首次给一两个初始兴趣（幂等）
    tick_day(state, r, *, day=None) -> list     每天演化：漂移 / 萌芽 / 偏科形成与消退
    snapshot(state) -> dict                     {interests, shifts, new_this_week, ...}
    on_experience(state, subject, valence, tag) 事件反向推动兴趣（由引擎接线）

================================ 为什么这样设计 ================================

一、新兴趣从哪来？

    兴趣不是凭空摇出来的骰子，每一颗都能指名道姓说出「谁带进来的」。
    这里只承认五种来源，每种都要在状态里找到证据才给权重：

    peer（同伴带入）       有人亲近度越高越可能；note 里写具体是谁。
    teacher（老师点燃）    任课老师这条线；正向体验累积得越多越可能。
    success（一次成功体验）读 evolution["exp"] 里各科的得分账本；哪科这几周
                         一直在赢，就从那科派生的兴趣里挑。
    serendipity（偶然接触）永远存在的兜底：走廊上看见别人在做、随手试了试。
    escape（逃避压力）     压力/心情越差权重越高，只能长出便宜又不费脑的那类兴趣。

    所以 interest_meta[tag] 里一定同时有 src 与 note（"被林小雨带着开始画画"）。
    这不是为了好看：没有来源的兴趣在叙事层无法回引，也就无法说服人；
    测试里「萌芽一定带来源」就是钉这一点的。

二、为什么不会一天冒出五个爱好？

    三道闸叠在一起，任何一道都能单独把爆炸按住：

    1. 全局冷却：一次萌芽之后重新投 7~21 天的骰（sprout_cool 逐日递减）。
       人的新鲜劲有下限，三天换一个的不是兴趣是新鲜感。
    2. 数量上限：MAX_INTERESTS = 5，且概率随已有数量线性下滑（饱和）。
       时间是零和的：同时认真喜欢五件事的高中生不存在。
    3. 概率基线：5.5%/天。配合上面两条，30 天的期望是 0~2 次，而不是 30 次。

    实测（tests/test_evolution.py 的 120 天轨迹）：开局 1 个兴趣，第 24 / 69 / 100 /
    117 天各萌芽一个，第 119 天走到上限 5 个。四个月长四个——这个斜率才叫「长大」，
    不叫「抽奖」。

三、偏科是怎么形成的？

    用的是同一个机制的两面：能力与情绪的互为正反馈。

        学会了 → 情绪好 → 更愿意投入 → 更容易学会（正反馈，滚雪球）
        学不会 → 情绪差 → 更不想碰 → 更学不会（负反馈，掉坑）

    所以判定必须是「能力高且情绪高」，单看一个都不成立：能力强但讨厌这科的人
    不是偏科，是硬撑；喜欢但学不好的也不是偏科，是白费劲。再加一条「连续 N 天」
    ——偏科是学期尺度的形状，不是某次考试的手感。

    「厌学·某科」用同一套计数器反向判定，阈值对称（情绪低且能力低）。
    两条都能消退：条件反过来、计数够了就摘标签，并给一段冷却期，
    防止「今天摘、明天挂」的抖动。

四、为什么记账塞进 state.evolution 而不新增 dataclass？

    合同要求老存档能读、不改 SCHEMA_VERSION，所以记账一律是可缺可错的 dict，
    每个字段的读取都走 _as_* 兜底：字段没了就用默认，类型脏了就当没有。
    演化层绝不允许因为一个脏字段把整局推进搞挂。

五、确定性

    所有随机都来自注入的 random.Random（不传则用 rng_for(seed, 日期) 派生），
    取数顺序固定（兴趣按标签排序、科目按 SUBJECTS_ALL 顺序），
    也绝不读系统时钟写状态——时间一律取 state.meta.last_tick，
    否则同一份存档两次回放出来的 shifts 会不一样。
"""
from __future__ import annotations

import random
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

# 包内加载优先；单测/冒烟把插件目录放进 sys.path 时退回绝对导入
try:
    from ..core.models import SUBJECTS_ALL, LifeEvent, WorldState, is_user_npc
    from ..core.rng import chance, choice, jitter, rng_for, weighted
except ImportError:  # pragma: no cover - 单测/冒烟以插件目录为根
    from core.models import SUBJECTS_ALL, LifeEvent, WorldState, is_user_npc
    from core.rng import chance, choice, jitter, rng_for, weighted


# ---------------------------------------------------------------- 常量

EVO_VERSION = 1

#: 同时认真喜欢的兴趣上限。达到就饱和，概率压到零。
MAX_INTERESTS = 5
#: 萌芽概率基线（每天）。5.5% 配合冷却与饱和，30 天期望 0~2 次。
SPROUT_BASE = 0.055
#: 萌芽后的全局冷却天数区间（含两端）。投骰决定，避免节律化。
SPROUT_COOLDOWN = (7, 21)

#: 不接触时的每日衰减；半衰期约 46 天。
INTEREST_DECAY = 0.985
#: 刚碰过的宽限天数：这几天内不掉，之后才开始算衰减。
DECAY_GRACE = 3
#: 强度低于此值视为「退了」，从 interests 里摘掉（meta 留档，便于回看）。
RETIRE_AT = 0.06

#: 偏科：情绪高 + 能力高，连续这么多天才落标签。
BIAS_EMOTION = 0.25
BIAS_ABILITY = 0.60
BIAS_DAYS = 10
#: 厌学：情绪低 + 能力低，同样连续 N 天。
AVERSIVE_EMOTION = -0.25
AVERSIVE_ABILITY = 0.38
AVERSIVE_DAYS = 10
#: 标签挂上之后，条件反向维持这么多天才摘掉。
RESOLVE_DAYS = 6
#: 摘标签后的冷却（天），防止「今天摘、明天挂」。
TAG_COOLDOWN_DAYS = BIAS_DAYS * 2

TAG_BIAS = "偏科·%s"
TAG_AVERSE = "厌学·%s"
BIAS_PREFIX = "偏科·"
AVERSE_PREFIX = "厌学·"

#: 单次体验对科目情绪的量级：0.08 * valence；连续十几天才能把情绪推过阈值。
EMOTION_GAIN = 0.08
#: 情绪的每日平复（往 0 拉一点点）。没有它，情绪会单方向漂到墙上。
EMOTION_RECOVER = 0.995
#: 正向体验给兴趣加温 / 负向体验给兴趣降温的量级。
#: 加温按渠道分档，并且都乘 (1 - 当前强度) 做边际递减：
#: 已经 0.9 的爱好不会因为第 20 次夸奖就变成 1.0，否则兴趣会两天顶到天花板、
#: 之后再也看不出变化（实测过，那是最难看的一条平线）。
WARM_GAIN = 0.05
WARM_BY_CHANNEL = {"tag": 0.05, "subject": 0.05, "domain": 0.04, "spill": 0.02}
#: 情绪外溢的门槛：只有「很强的一次好/坏事」才会顺带改变对最爱那件事的热度。
SPILL_MIN_VALENCE = 0.60
COOL_GAIN = 0.03

#: 体验账本的每日遗忘（半衰期约 8 天）：只有「这几周一直在赢」才算数。
EXP_FADE = 0.92
#: shifts 只留最近这么多条，避免存档无限长。
SHIFTS_CAP = 40

#: 萌芽来源（可解释性的枚举）。legacy = 老存档里本来就有，只补记账不改数值。
SRC_PEER = "peer"
SRC_SERENDIPITY = "serendipity"
SRC_TEACHER = "teacher"
SRC_SUCCESS = "success"
SRC_ESCAPE = "escape"
SRC_LEGACY = "legacy"
SOURCES = (SRC_PEER, SRC_SERENDIPITY, SRC_TEACHER, SRC_SUCCESS, SRC_ESCAPE, SRC_LEGACY)

#: 来源 -> 人话（WebUI 与事件文本共用，保证两边口径一致）
SOURCE_LABEL: Dict[str, str] = {
    SRC_PEER: "同伴带入",
    SRC_SERENDIPITY: "偶然接触",
    SRC_TEACHER: "老师点燃",
    SRC_SUCCESS: "一次成功体验",
    SRC_ESCAPE: "逃避压力",
    SRC_LEGACY: "存档遗留",
}

#: 事件 tags 里放的来源词（中文更好读，WebUI 与叙事层直接筛）
SOURCE_TAG: Dict[str, str] = {
    SRC_PEER: "同伴",
    SRC_SERENDIPITY: "偶然",
    SRC_TEACHER: "老师",
    SRC_SUCCESS: "成功体验",
    SRC_ESCAPE: "逃避",
    SRC_LEGACY: "旧存档",
}

#: 兴趣池：标签 -> 类别。类别让「逃避压力」只长出便宜的那一类，
#: 也让某科的成功能派生出气质相符的兴趣。
INTEREST_POOL: Dict[str, str] = {
    "打篮球": "sport",
    "跑步": "sport",
    "打羽毛球": "sport",
    "打乒乓": "sport",
    "画画": "art",
    "弹吉他": "art",
    "摄影": "art",
    "看小说": "media",
    "看番": "media",
    "听歌": "media",
    "刷短视频": "media",
    "看科普视频": "media",
    "看美剧": "media",
    "看新闻": "media",
    "看历史书": "media",
    "看地图": "media",
    "写手账": "craft",
    "折纸": "craft",
    "拼模型": "craft",
    "养小盆栽": "craft",
    "写小代码": "craft",
    "做饭": "craft",
    "琢磨难题": "study",
    "拼乐高": "craft",
    "织围巾": "craft",
    "烘焙": "craft",
    "练字": "art",
    "剪视频": "art",
    "写诗": "art",
    "打游戏": "media",
}

#: 「逃避压力」只能长出这一类：不需要装备、不用出门、随手就能开始。
_ESCAPE_KINDS = ("media",)

#: 科目 -> 这科的成功能派生出的兴趣（成功体验要有具体落点，
#: 不能是空的「我爱学习」）。
SUBJECT_INTEREST: Dict[str, str] = {
    "语文": "看小说",
    "数学": "琢磨难题",
    "英语": "看美剧",
    "物理": "看科普视频",
    "化学": "看科普视频",
    "生物": "养小盆栽",
    "政治": "看新闻",
    "历史": "看历史书",
    "地理": "看地图",
    "体育": "打篮球",
    "音乐": "听歌",
    "美术": "画画",
    "信息": "写小代码",
}

#: 事件标签里若是这些词，就按类别找一个已有的同类兴趣加温。
TAG_DOMAIN: Dict[str, str] = {
    "运动": "sport",
    "体育": "sport",
    "画画": "art",
    "美术": "art",
    "艺术": "art",
    "阅读": "media",
    "看书": "media",
    "手工": "craft",
    "编程": "craft",
}

# 没有写成人设时的日常兴趣池。兴趣不是人设模板：不从「拼模型」开局，
# 它只在人设确实喜欢/手头有这件作品时由 core.persona_start 带入，或日后自然长出来。
_INITIAL_POOL: Tuple[str, ...] = (
    "看小说", "听歌", "打篮球", "画画", "刷短视频", "打羽毛球",
    "写手账", "看番", "跑步", "拼乐高", "写诗", "打游戏", "摄影", "烘焙",
)


# ---------------------------------------------------------------- 小工具

def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return lo
    if v != v:                                  # NaN
        return lo
    return max(lo, min(hi, v))


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return default if out != out else out


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_str(value: Any, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _store(state: WorldState) -> Dict[str, Any]:
    """拿到 state.evolution，并保证它是 dict（老存档可能是 None 或被写坏）。"""
    box = getattr(state, "evolution", None)
    if not isinstance(box, dict):
        box = {}
        state.evolution = box
    return box


def _row(box: Dict[str, Any], key: str) -> Dict[str, Any]:
    """取一个「必须是 dict」的子账本；类型不对就换一个新的。"""
    value = box.get(key)
    if not isinstance(value, dict):
        value = {}
        box[key] = value
    return value


def _rows(box: Dict[str, Any], key: str) -> List[Dict[str, Any]]:
    """取一个「元素必须是 dict」的列表账本，顺手剔掉脏元素。"""
    value = box.get(key)
    if not isinstance(value, list):
        value = []
        box[key] = value
    cleaned = [x for x in value if isinstance(x, dict)]
    if len(cleaned) != len(value):
        box[key] = cleaned
    return box[key]


def _day_of(state: WorldState) -> date:
    """仿真日期：优先 state.meta.last_tick（回放一致），取不到才退回今天。"""
    stamp = _as_str(getattr(getattr(state, "meta", None), "last_tick", ""))
    if stamp:
        try:
            return datetime.fromisoformat(stamp).date()
        except ValueError:
            pass
    return date.today()


def _stamp(state: WorldState, day: date) -> str:
    """事件时间戳：有落在 day 当天的仿真时刻就用它（秒级），否则落到 day 当天 22:00。

    绝不写 datetime.now()：同一份存档两次回放必须逐字节一致。
    day 的日结在次日 00:00 才执行时，last_tick 已经是次日的零点；
    这不算「day 的时刻」，否则结算日的演化会被标到次日凌晨。
    """
    stamp = _as_str(getattr(getattr(state, "meta", None), "last_tick", ""))
    if stamp:
        try:
            moment = datetime.fromisoformat(stamp).replace(microsecond=0)
            if moment.date() == day:
                return moment.isoformat()
        except ValueError:
            pass
    return day.isoformat() + "T22:00:00"


def _week_key(day: date) -> str:
    """ISO 周编号，用来切「本周新出现」。用 isocalendar 而不是自己算，
    跨年那一周（12/29 可能属于次年 W01）才不会错位。"""
    iso = day.isocalendar()
    return "%04d-W%02d" % (iso[0], iso[1])


def _seed_of(state: WorldState, seed: Optional[int] = None) -> int:
    if seed is not None:
        return int(seed)
    return _as_int(getattr(getattr(state, "meta", None), "seed", 0), 0)


def _push_shift(box: Dict[str, Any], day: date, kind: str, text: str,
                *, tag: str = "", subject: str = "", src: str = "") -> None:
    """记一条变化。所有对外可见的「她身上起了什么变化」都从这里出。"""
    rows = _rows(box, "shifts")
    rows.append({
        "d": day.isoformat(),
        "week": _week_key(day),
        "kind": kind,
        "tag": tag,
        "subject": subject,
        "src": src,
        "text": text,
    })
    if len(rows) > SHIFTS_CAP:
        del rows[: len(rows) - SHIFTS_CAP]


def _event(state: WorldState, day: date, kind: str, text: str, valence: float,
           tags: List[str], meta: Dict[str, Any], weight: float = 1.0) -> LifeEvent:
    return LifeEvent(
        at=_stamp(state, day),
        slot="evolution",
        kind=kind,
        actors=[],
        valence=_clamp(valence, -1.0, 1.0),
        text=text,
        tags=list(tags),
        meta=dict(meta),
        weight=float(weight),
    )


# ---------------------------------------------------------------- 初始化

def ensure(state: WorldState, seed: Optional[int] = None) -> None:
    """幂等：补齐记账结构，第一次给一两个初始兴趣。

    初始兴趣只在「从没有过兴趣、也没种过」时给一次；之后兴趣全退光也不会复活——
    一个高中生不会在十七岁重新随机长出第一爱好，那属于重新开局。
    """
    box = _store(state)
    seed_val = _seed_of(state, seed)
    day = _day_of(state)
    key = day.isoformat()

    box.setdefault("version", EVO_VERSION)
    meta = _row(box, "interest_meta")
    box.setdefault("shifts", [])
    box.setdefault("subjects", {})
    box.setdefault("exp", {})
    box.setdefault("week_key", "")
    box.setdefault("week_new", [])
    box.setdefault("sprout_cool", 0)
    box.setdefault("last_day", "")
    box.setdefault("tick_count", 0)


    try:
        try:
            from ..core.stages import stage_of_state
        except ImportError:
            from core.stages import stage_of_state
        stage_word = {"junior": "初中", "college": "大学"}.get(stage_of_state(state), "高中")
    except Exception:
        stage_word = "高中"
    stage_start = {"junior": "刚上初中", "college": "刚上大学", "senior": "刚上高一"}.get(stage_word, "刚开学")
    self_state = state.self_state
    interests = getattr(self_state, "interests", None)
    if not isinstance(interests, dict):
        interests = {}
        self_state.interests = interests

    if not bool(box.get("seeded")):
        if not interests:
            r = rng_for(seed_val, "evolution", "birth")
            count = 2 if chance(r, 0.55) else 1
            picked: List[str] = []
            for _ in range(count):
                left = [t for t in sorted(_INITIAL_POOL) if t not in picked]
                if not left:
                    break
                tag = choice(r, left)
                picked.append(tag)
                interests[tag] = round(jitter(r, 0.42, 0.72), 4)
                meta[tag] = {
                    "born": key,
                    "src": SRC_SERENDIPITY,
                    "note": "上了%s自己慢慢喜欢上的%s" % (stage_word, tag),
                    "last": key,
                    "peak": interests[tag],
                }
            if picked:
                # 用 seed 而不是 sprout：初始兴趣不是「萌芽」，统计萌芽密度时不能算进来。
                _push_shift(box, day, "seed", "%s，喜欢%s" % (stage_start, "、".join(picked)),
                            tag="、".join(picked), src=SRC_SERENDIPITY)
        box["seeded"] = True

    # 老存档可能已有兴趣却没有记账（没 src / 没 last）：补成 legacy，
    # 并把 last 设成今天，否则第一个 tick 就会按「很久没碰」狠狠干一次衰减。
    for tag in sorted(interests):
        interests[tag] = round(_clamp(interests[tag]), 4)
        row = meta.get(tag)
        if not isinstance(row, dict):
            row = {}
            meta[tag] = row
        row.setdefault("born", key)
        row.setdefault("src", SRC_LEGACY)
        row.setdefault("note", "存档里本来就有这个兴趣")
        row.setdefault("last", key)
        row.setdefault("peak", interests[tag])
        if row.get("src") not in SOURCES:
            row["src"] = SRC_LEGACY


# ---------------------------------------------------------------- 兴趣漂移

def _drift_interests(state: WorldState, box: Dict[str, Any], day: date) -> List[LifeEvent]:
    """没碰就慢慢淡，碰过就保持。强度永不落成负数。"""
    interests = state.self_state.interests
    meta = _row(box, "interest_meta")
    events: List[LifeEvent] = []
    key = day.isoformat()

    for tag in sorted(interests):
        cur = _clamp(interests[tag])
        row = meta.get(tag)
        if not isinstance(row, dict):
            row = {}
            meta[tag] = row
        row.setdefault("last", key)
        try:
            last_day = datetime.fromisoformat(_as_str(row.get("last"), key)).date()
        except ValueError:
            last_day = day
        idle = max(0, (day - last_day).days)

        # 只乘一次当天的系数：cur 是昨天已经衰减过的值，再乘 idle 次方就是复利，
        # 越闲置掉得越快（实测 22 天能把 0.62 掉到 0.10，那是崩塌不是淡忘）。
        new = cur if idle <= DECAY_GRACE else cur * INTEREST_DECAY
        new = _clamp(new)                # 乘法但每步夹紧：负数不可能出现

        if new <= RETIRE_AT:
            interests.pop(tag, None)
            row["retired"] = key
            text = "%s很久没碰了，慢慢就淡了" % tag
            _push_shift(box, day, "fade", text, tag=tag)
            events.append(_event(state, day, "自我", text, -0.10,
                                 ["演化", "兴趣", "淡了"],
                                 {"evo": "fade", "tag": tag}))
            continue
        interests[tag] = round(new, 4)
    return events


# ---------------------------------------------------------------- 偏科 / 厌学

def _settle_subjects(state: WorldState, box: Dict[str, Any], day: date) -> List[LifeEvent]:
    """科目级日结：情绪平复 + 偏科/厌学的计数与落标签。

    ability 在这里只读不写：它由课堂事件与考试决定，演化层改它就是抢权。
    我们只负责观察「能力与情绪同时站在哪一边」，并把形状记下来。
    """
    vitae = state.vitae
    if hasattr(vitae, "ensure_all"):
        vitae.ensure_all()
    subj = _row(box, "subjects")
    tags = state.self_state.tags
    events: List[LifeEvent] = []
    key = day.isoformat()

    for name in SUBJECTS_ALL:
        emo = _clamp(_as_float(vitae.emotion.get(name, 0.0), 0.0), -1.0, 1.0)
        emo = _clamp(emo * EMOTION_RECOVER, -1.0, 1.0)      # 情绪自己会平复一点
        vitae.emotion[name] = round(emo, 4)
        ability = _clamp(_as_float(vitae.ability.get(name, 0.45), 0.45))

        row = subj.get(name)
        if not isinstance(row, dict):
            row = {}
            subj[name] = row

        row["cool"] = max(0, _as_int(row.get("cool"), 0) - 1)
        row["acool"] = max(0, _as_int(row.get("acool"), 0) - 1)

        high = emo >= BIAS_EMOTION and ability >= BIAS_ABILITY
        low = emo <= AVERSIVE_EMOTION and ability <= AVERSIVE_ABILITY

        # 「连续 N 天」允许偶尔断一天：计数退一步而不是清零，
        # 否则一次感冒请假就能把攒了半学期的形状抹掉，不像人。
        streak_hi = _as_int(row.get("hi"), 0)
        row["hi"] = streak_hi + 1 if high else max(0, streak_hi - 1)
        streak_lo = _as_int(row.get("lo"), 0)
        row["lo"] = streak_lo + 1 if low else max(0, streak_lo - 1)

        events.extend(_settle_bias(state, box, row, tags, name, high, day, key, ability))
        events.extend(_settle_averse(state, box, row, tags, name, low, day, key, ability))
    return events


def _settle_bias(state: WorldState, box: Dict[str, Any], row: Dict[str, Any],
                 tags: List[str], name: str, high: bool, day: date, key: str,
                 ability: float) -> List[LifeEvent]:
    """偏科标签：条件成立够久就挂，条件反向够久就摘。"""
    tag = TAG_BIAS % name
    events: List[LifeEvent] = []

    if bool(row.get("bias")):
        row["off"] = 0 if high else _as_int(row.get("off"), 0) + 1
        if _as_int(row.get("off"), 0) >= RESOLVE_DAYS:
            row["bias"] = False
            row["off"] = 0
            row["cool"] = TAG_COOLDOWN_DAYS
            if tag in tags:
                tags.remove(tag)
            text = "%s不再像前阵子那样占满脑子了" % name
            _push_shift(box, day, "bias_off", text, subject=name, tag=tag)
            events.append(_event(state, day, "学业", text, 0.05,
                                 ["演化", "偏科", name],
                                 {"evo": "bias_off", "subject": name}))
        return events

    if high and _as_int(row.get("hi"), 0) >= BIAS_DAYS and _as_int(row.get("cool"), 0) <= 0:
        added = state.self_state.add_tag(tag)
        row["bias"] = True
        row["off"] = 0
        row.setdefault("since", key)
        if added:
            text = "%s越学越顺，心思都往这科上偏了" % name
            _push_shift(box, day, "bias", text, subject=name, tag=tag)
            events.append(_event(state, day, "学业", text, 0.25,
                                 ["演化", "偏科", name],
                                 {"evo": "bias", "subject": name,
                                  "ability": round(_clamp(ability), 3)}))
    return events


def _settle_averse(state: WorldState, box: Dict[str, Any], row: Dict[str, Any],
                   tags: List[str], name: str, low: bool, day: date, key: str,
                   ability: float) -> List[LifeEvent]:
    """厌学标签：同一套计数器，方向反过来。"""
    tag = TAG_AVERSE % name
    events: List[LifeEvent] = []

    if bool(row.get("averse")):
        row["aoff"] = 0 if low else _as_int(row.get("aoff"), 0) + 1
        if _as_int(row.get("aoff"), 0) >= RESOLVE_DAYS:
            row["averse"] = False
            row["aoff"] = 0
            row["acool"] = TAG_COOLDOWN_DAYS
            if tag in tags:
                tags.remove(tag)
            text = "%s没那么讨厌了，至少能坐下来翻两页" % name
            _push_shift(box, day, "aversion_off", text, subject=name, tag=tag)
            events.append(_event(state, day, "学业", text, 0.10,
                                 ["演化", "厌学", name],
                                 {"evo": "aversion_off", "subject": name}))
        return events

    if low and _as_int(row.get("lo"), 0) >= AVERSIVE_DAYS and _as_int(row.get("acool"), 0) <= 0:
        added = state.self_state.add_tag(tag)
        row["averse"] = True
        row["aoff"] = 0
        row.setdefault("asince", key)
        if added:
            text = "一看到%s就烦，这门课是越落越远了" % name
            _push_shift(box, day, "aversion", text, subject=name, tag=tag)
            events.append(_event(state, day, "学业", text, -0.30,
                                 ["演化", "厌学", name],
                                 {"evo": "aversion", "subject": name,
                                  "ability": round(_clamp(ability), 3)}))
    return events


# ---------------------------------------------------------------- 萌芽

def _decay_exp(box: Dict[str, Any]) -> float:
    """体验账本每日遗忘，返回「最近还热着」的正向体验总量（供成功体验加权）。"""
    exp = _row(box, "exp")
    total = 0.0
    for subject in sorted(exp):
        row = exp.get(subject)
        if not isinstance(row, dict):
            exp[subject] = {}
            continue
        row["pos"] = round(_as_float(row.get("pos"), 0.0) * EXP_FADE, 4)
        row["neg"] = round(_as_float(row.get("neg"), 0.0) * EXP_FADE, 4)
        total += row["pos"]
    return total


def _best_win_subject(box: Dict[str, Any]) -> str:
    """这几周赢得最多的那一科（同分按 SUBJECTS_ALL 顺序先到先得，保证确定性）。"""
    exp = _row(box, "exp")
    best, best_pos = "", 0.0
    for name in SUBJECTS_ALL:
        row = exp.get(name)
        if not isinstance(row, dict):
            continue
        pos = _as_float(row.get("pos"), 0.0)
        if pos > best_pos:
            best, best_pos = name, pos
    return best


def _closest_npc(state: WorldState) -> Tuple[str, float]:
    """最亲近的那个**同学**（把兴趣带进来的人）。没有名单就退化成「同学」。

    「用户」不参与：他是对话对象，不是同班的人。兴趣的「同伴带入」必须落在
    具体某个同学身上，否则 note 会写成「被你带着开始画画」——那是另一层关系，
    不该混进班级社会的演化账本里。
    """
    best_name, best_close = "同学", 0.0
    for npc in getattr(state, "npcs", None) or []:
        if is_user_npc(npc):
            continue
        name = _as_str(getattr(npc, "name", ""), "")
        if not name:
            continue
        close = _clamp(_as_float(getattr(npc, "closeness", 0.0), 0.0))
        if close > best_close:
            best_name, best_close = name, close
    return best_name, best_close


def _source_weights(state: WorldState, box: Dict[str, Any],
                    win_subject: str) -> List[Tuple[str, float]]:
    """每种来源的权重都要在状态里有证据，没证据的只留一点底噪。"""
    needs = state.needs
    stress = _clamp(_as_float(needs.stress, 0.3))
    mood = _clamp(_as_float(needs.mood, 0.55))
    _, closeness = _closest_npc(state)
    win = 0.0
    if win_subject:
        row = _row(box, "exp").get(win_subject)
        if isinstance(row, dict):
            win = _as_float(row.get("pos"), 0.0)

    return [
        # 偶然接触永远在：走廊上看见、被人塞了一本书、随手试了试。
        (SRC_SERENDIPITY, 1.00),
        # 同伴带入：越亲近的人越能把你拖进一件事。
        (SRC_PEER, 0.55 + 1.70 * closeness),
        # 老师点燃：一句「你这段想得挺对」比十次作业更有用。
        (SRC_TEACHER, 0.60 + 0.30 * min(4.0, win)),
        # 一次成功体验：账本里一直在赢的科目，会顺着长出一个兴趣。
        (SRC_SUCCESS, 0.20 + 0.90 * min(4.0, win)),
        # 逃避压力：越累越烦，越容易钻进便宜又不费脑的东西里。
        (SRC_ESCAPE, 0.15 + 2.00 * max(0.0, stress - 0.50) + 1.40 * max(0.0, 0.45 - mood)),
    ]


def _pick_tag(state: WorldState, src: str, win_subject: str,
              r: random.Random) -> str:
    """按来源挑一个还没拥有的兴趣标签；挑不到就返回空串。"""
    owned = set(state.self_state.interests)
    free = [t for t in sorted(INTEREST_POOL) if t not in owned]
    if not free:
        return ""

    if src == SRC_SUCCESS and win_subject:
        preferred = SUBJECT_INTEREST.get(win_subject, "")
        if preferred and preferred not in owned:
            return preferred
    if src == SRC_ESCAPE:
        cheap = [t for t in free if INTEREST_POOL.get(t) in _ESCAPE_KINDS]
        if cheap:
            return choice(r, cheap)
    return choice(r, free)


def _teacher_name(subject: str) -> str:
    """任课老师的真名，与 core.events.TEACHERS 共用同一份数据。

    延迟导入而不是模块级 import：主管接下来要在 events 里调 on_experience，
    两边模块级互相 import 会成环。取不到就退化成「某科老师」，不影响机制。
    """
    if not subject:
        return ""
    try:
        from ..core.events import TEACHERS
    except ImportError:  # pragma: no cover - 单测以插件目录为根
        try:
            from core.events import TEACHERS
        except ImportError:
            return "%s老师" % subject
    row = TEACHERS.get(subject)
    return row[0] if row else "%s老师" % subject


def _is_home_day(state: WorldState, day: date) -> bool:
    """当天是不是在家（周末/假期/走读放学后整天在家）。

    萌芽备注会写到「老师课上」「走廊」这类只有在校成立的场景词，
    在家的日子里这两条来源根本不成立。取不到校历就按在校算，保持老行为。
    """
    try:
        try:
            from ..core.rhythm import is_home_day
        except ImportError:  # pragma: no cover - 单测以插件目录为根
            from core.rhythm import is_home_day
    except ImportError:
        return False
    try:
        return bool(is_home_day(state, day))
    except Exception:  # noqa: BLE001 - 校历算不出来就别拦着萌芽
        return False


def _sprout_note(src: str, tag: str, who: str, subject: str,
                 at_home: bool = False) -> str:
    """萌芽必须带来源，也就必须写得出这句话。写不出来说明这个来源不该成立。"""
    if src == SRC_PEER:
        return "被%s带着开始%s" % (who, tag)
    if src == SRC_TEACHER:
        return "%s课上顺口那句，让我对%s上了心" % (who or "老师", tag)
    if src == SRC_SUCCESS:
        return "%s这阵子一直在赢，连带把%s也带起来了" % (subject or "功课", tag)
    if src == SRC_ESCAPE:
        return "作业压得喘不过气，靠%s躲一会儿" % tag
    if at_home:
        # 在家没有走廊：看见可以发生在任何地方（楼下、路上、屏幕里），措辞不锚场景
        return "偶然看见别人%s，自己也跟着试了试" % tag
    return "在走廊上看见别人%s，随手也试了试" % tag


def _maybe_sprout(state: WorldState, box: Dict[str, Any], day: date,
                  r: random.Random) -> List[LifeEvent]:
    """萌芽判定：闸门 -> 概率 -> 选源 -> 选标签 -> 记账。"""
    interests = state.self_state.interests
    # 账本遗忘必须在闸门之前：否则满员/冷却的这段时间账本一直热着，
    # 一旦空出位置就用一个过期的"成功体验存量"把概率顶满。
    exp_total = _decay_exp(box)

    cool = _as_int(box.get("sprout_cool"), 0)
    if cool > 0:
        box["sprout_cool"] = cool - 1
        return []
    owned = len(interests)
    if owned >= MAX_INTERESTS:
        return []                                  # 饱和：满了就完全不再冒

    # 概率 = 基线 × 饱和系数 + 近期成功体验的加成（封顶，避免账本一热就刷）
    saturation = 1.0 - 0.55 * (owned / float(MAX_INTERESTS))
    p = SPROUT_BASE * saturation + min(0.06, 0.012 * exp_total)
    if not chance(r, p):
        return []

    win_subject = _best_win_subject(box)
    # 在家日没有课堂，也没有「走廊上看见」：老师点燃这条来源直接排除，
    # 偶然接触的备注换中性措辞，别让周末的萌芽写「课上顺口那句」。
    at_home = _is_home_day(state, day)
    weights = _source_weights(state, box, win_subject)
    if at_home:
        weights = [(s, w) for s, w in weights if s != SRC_TEACHER]
    src = weighted(r, weights)
    tag = _pick_tag(state, src, win_subject, r)
    if not tag:
        return []

    who, _ = _closest_npc(state)
    if src == SRC_TEACHER:
        who = _teacher_name(win_subject)
    note = _sprout_note(src, tag, who, win_subject, at_home=at_home)
    strength = round(jitter(r, 0.26, 0.38), 4)

    interests[tag] = strength
    meta = _row(box, "interest_meta")
    meta[tag] = {
        "born": day.isoformat(),
        "src": src,
        "note": note,
        "last": day.isoformat(),
        "peak": strength,
        "by": who,
        "subject": win_subject if src == SRC_SUCCESS else "",
    }
    box["sprout_cool"] = r.randrange(SPROUT_COOLDOWN[0], SPROUT_COOLDOWN[1] + 1)

    new = _rows(box, "week_new")
    new.append({"tag": tag, "d": day.isoformat(), "week": _week_key(day), "src": src})
    if len(new) > 12:
        del new[: len(new) - 12]

    _push_shift(box, day, "sprout",
                "新兴趣：%s（%s）" % (tag, SOURCE_LABEL.get(src, src)),
                tag=tag, src=src)
    return [_event(state, day, "自我", note, 0.35,
                   ["演化", "兴趣", SOURCE_TAG.get(src, src)],
                   {"evo": "sprout", "tag": tag, "src": src,
                    "strength": strength, "note": note}, weight=1.3)]


# ---------------------------------------------------------------- 日结

def tick_day(state: WorldState, r: Optional[random.Random] = None,
             *, day: Optional[date] = None) -> List[LifeEvent]:
    """每天推一次演化，返回值得进回忆的事件（可能为空）。

    day 是给测试与补算用的可选覆盖；正常调用取 state.meta.last_tick 的日期。
    同一天重复调用是安全的：第二次起直接返回空列表，不会把漂移走两遍。
    """
    seed_val = _seed_of(state)
    today = day or _day_of(state)
    key = today.isoformat()
    box = _store(state)
    ensure(state, seed_val)                 # 老存档在这里自动补记账

    if _as_str(box.get("last_day")) == key:
        return []
    box["last_day"] = key
    box["version"] = EVO_VERSION
    box["tick_count"] = _as_int(box.get("tick_count"), 0) + 1

    if r is None:
        r = rng_for(seed_val, key, "evolution")

    events: List[LifeEvent] = []
    events.extend(_drift_interests(state, box, today))
    events.extend(_settle_subjects(state, box, today))
    events.extend(_maybe_sprout(state, box, today, r))

    week_key = _week_key(today)
    if _as_str(box.get("week_key")) != week_key:
        box["week_key"] = week_key
    return events


# ---------------------------------------------------------------- 事件反推

def _warm_target(state: WorldState, subject: str, tag: str,
                 valence: float) -> Tuple[str, str]:
    """这次体验最该加温（降温）哪个兴趣，以及它是从哪条渠道来的。

    渠道决定力度：点名到兴趣本身最直接，科目派生次之，情绪外溢最轻。
    返回 ("", "") 表示这次体验落不到任何兴趣上——这是常态，不是异常。
    """
    interests = getattr(state.self_state, "interests", None)
    if not isinstance(interests, dict) or not interests:
        return "", ""
    if tag and tag in interests:
        return tag, "tag"
    preferred = SUBJECT_INTEREST.get(subject, "")
    if preferred and preferred in interests:
        return preferred, "subject"
    kind = TAG_DOMAIN.get(tag, "")
    if kind:
        same = [(t, _clamp(v)) for t, v in sorted(interests.items())
                if INTEREST_POOL.get(t) == kind]
        if same:
            return max(same, key=lambda kv: (kv[1], kv[0]))[0], "domain"
    if abs(valence) >= SPILL_MIN_VALENCE:
        # 情绪外溢：一次很强的好/坏事，会顺带改变对最上心那件事的热度。
        pairs = [(t, _clamp(v)) for t, v in sorted(interests.items())]
        return max(pairs, key=lambda kv: (kv[1], kv[0]))[0], "spill"
    return "", ""


def on_experience(state: WorldState, subject: Optional[str], valence: float,
                  tag: str = "") -> None:
    """一次体验落到兴趣与科目情绪上。由事件层调用（主管接线）。

    - 科目情绪：valence * 0.08，正负同名。这是偏科正反馈里「情绪」的那一半。
    - 兴趣加温：给对应兴趣 +/- 一小笔（正向按渠道 0.02~0.05 并乘边际递减，
      负向 0.03），这是「越来越喜欢」和「慢慢不上心」的来源。
    - 记账：evolution["exp"] 里各科正负体验的遗忘账本，供萌芽挑来源。
    - 未知科目 / 脏 valence / 空兴趣一律安静退场，不抛异常也不写坏存档。
    """
    seed_val = _seed_of(state)
    ensure(state, seed_val)
    val = _clamp(_as_float(valence, 0.0), -1.0, 1.0)
    if abs(val) < 1e-9:
        return

    box = _store(state)
    name = _as_str(subject, "").strip()
    day = _day_of(state)
    key = day.isoformat()
    text_tag = _as_str(tag, "")

    if name in SUBJECTS_ALL:
        vitae = state.vitae
        if hasattr(vitae, "ensure_all"):
            vitae.ensure_all()
        emo = _clamp(_as_float(vitae.emotion.get(name, 0.0), 0.0), -1.0, 1.0)
        vitae.emotion[name] = round(_clamp(emo + val * EMOTION_GAIN, -1.0, 1.0), 4)

        exp = _row(box, "exp")
        row = exp.get(name)
        if not isinstance(row, dict):
            row = {}
            exp[name] = row
        if val > 0:
            row["pos"] = round(_as_float(row.get("pos"), 0.0) + val, 4)
        else:
            row["neg"] = round(_as_float(row.get("neg"), 0.0) - val, 4)
        row["d"] = key

    target, channel = _warm_target(state, name, text_tag, val)
    if not target:
        return
    if channel == "spill" and val < 0:
        # 心情差不会让人不爱那件事，只是没力气做。所以外溢只加温不降温；
        # 降温只走「这一科反复失手」的科目渠道（一直做不出来，确实会不想玩了）。
        return

    before = _clamp(state.self_state.interests.get(target, 0.0))
    if val > 0:
        # 边际递减：越喜欢，再喜欢一点越难。没有这一项，兴趣两天就顶到 1.0。
        delta = val * WARM_BY_CHANNEL.get(channel, WARM_GAIN) * (1.0 - before)
    else:
        delta = val * COOL_GAIN
    after = _clamp(state.self_state.bump_interest(target, delta))

    meta = _row(box, "interest_meta")
    info = meta.get(target)
    if not isinstance(info, dict):
        info = {}
        meta[target] = info
    info["last"] = key                       # 碰过了：这一段时间不衰减
    info["peak"] = round(max(_as_float(info.get("peak"), after), after), 4)

    # 只在跨过明显线时留一条 shift，免得记录被 0.001 级的抖动刷成一堆噪音。
    if before < 0.75 <= after:
        _push_shift(box, day, "grow", "越来越喜欢%s了" % target, tag=target)
    elif before > 0.15 >= after:
        _push_shift(box, day, "cool", "对%s没那么上心了" % target, tag=target)


# ---------------------------------------------------------------- 快照

def snapshot(state: WorldState) -> dict:
    """给 WebUI 的只读视图：当前兴趣、本周新出现的、最近的变化记录、标签形状。"""
    box = _store(state)
    meta = _row(box, "interest_meta")
    day = _day_of(state)
    week_key = _week_key(day)

    interests: List[Dict[str, Any]] = []
    for tag, raw in sorted(state.self_state.interests.items(),
                           key=lambda kv: (-_clamp(kv[1]), kv[0])):
        info = meta.get(tag) if isinstance(meta.get(tag), dict) else {}
        src = _as_str(info.get("src"), SRC_LEGACY)
        interests.append({
            "tag": tag,
            "kind": INTEREST_POOL.get(tag, "other"),
            "strength": round(_clamp(raw), 3),
            "born": _as_str(info.get("born")),
            "last": _as_str(info.get("last")),
            "source": src,
            "source_label": SOURCE_LABEL.get(src, src),
            "note": _as_str(info.get("note")),
        })

    new_this_week = [row.get("tag", "") for row in _rows(box, "week_new")
                     if _as_str(row.get("week")) == week_key and row.get("tag")]

    shifts = []
    for row in reversed(_rows(box, "shifts")):
        shifts.append({
            "d": _as_str(row.get("d")),
            "kind": _as_str(row.get("kind")),
            "tag": _as_str(row.get("tag")),
            "subject": _as_str(row.get("subject")),
            "source": _as_str(row.get("src")),
            "text": _as_str(row.get("text")),
        })

    tags = list(state.self_state.tags)
    biases = sorted(t[len(BIAS_PREFIX):] for t in tags if t.startswith(BIAS_PREFIX))
    aversions = sorted(t[len(AVERSE_PREFIX):] for t in tags if t.startswith(AVERSE_PREFIX))

    return {
        "interests": interests,
        "count": len(interests),
        "cap": MAX_INTERESTS,
        "new_this_week": new_this_week,
        "week": week_key,
        "shifts": shifts,
        "biases": biases,
        "aversions": aversions,
        "seeded": bool(box.get("seeded")),
        "tick_count": _as_int(box.get("tick_count"), 0),
    }


__all__ = [
    "EVO_VERSION", "MAX_INTERESTS", "SPROUT_BASE", "SPROUT_COOLDOWN",
    "INTEREST_DECAY", "DECAY_GRACE", "RETIRE_AT", "BIAS_DAYS", "AVERSIVE_DAYS",
    "RESOLVE_DAYS", "TAG_BIAS", "TAG_AVERSE", "BIAS_PREFIX", "AVERSE_PREFIX",
    "SOURCES", "SOURCE_LABEL", "SOURCE_TAG", "INTEREST_POOL",
    "SUBJECT_INTEREST", "EMOTION_GAIN", "WARM_GAIN", "WARM_BY_CHANNEL",
    "SPILL_MIN_VALENCE", "COOL_GAIN",
    "ensure", "tick_day", "on_experience", "snapshot",
]
