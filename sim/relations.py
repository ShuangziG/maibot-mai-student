# -*- coding: utf-8 -*-
"""sim/relations.py —— NPC 关系网：人情债 / 记恨 / 偏爱 / 冲突四级

职责（架构文档五点五节 sim/relations.py 的签名合同）：

- `ensure_roster()`：首次生成 6~8 个 NPC（同桌、死党、班长、班主任、妈妈，
  外加隔壁班同学 / 食堂阿姨 / 宿管里随机 1~3 个），各有 base 立场。
- `maybe_event()`：时段级的人际互动抽样（借作业、借钱、帮忙、被比较、被出卖…）。
- `daily_drift()`：日结漂移——**人情债随时间淡化**，**记恨在冷战里发酵**，
  偏爱会淡，亲密度向角色基线回归，冷战久了有概率自然降温。
- `escalate()` / `reconcile()`：冲突升级一级 / 和解一级，都带触发条件与冷却。

冷却怎么存：models.py 的 NPCState 没有专门的冷却字段（合同不改），
所以冷却标记写进 `npc.memory`，形如 `"冲突@2026-12-12T10:00:00"`；
时间基准取 `state.meta.last_tick`（回放一致），取不到才退回系统时间。
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 包内加载优先；单测/冒烟把插件目录放进 sys.path 时退回绝对导入
try:
    from ..core.models import (
        GENDER_FEMALE, GENDER_MALE, ROLE_USER, USER_NPC_ID, USER_NPC_NAME,
        LifeEvent, NPCState, WorldState, is_user_npc, normalize_gender, pronoun_of,
    )
    from ..core import clock
    from ..core.rng import chance, rng_for, weighted
    from . import game_flavor
except ImportError:  # pragma: no cover - 单测/冒烟以插件目录为根
    from core.models import (
        GENDER_FEMALE, GENDER_MALE, ROLE_USER, USER_NPC_ID, USER_NPC_NAME,
        LifeEvent, NPCState, WorldState, is_user_npc, normalize_gender, pronoun_of,
    )
    from core import clock
    from core.rng import chance, rng_for, weighted
    from sim import game_flavor


# ---------------------------------------------------------------- 常量

# ---------------------------------------------------------------- 性别与亲近上限
#
# 主角是女高中生。跟谁走得近，这件事必须按性别分档，否则推演几天就会出现
# 「跟某个男同学亲密 0.8」这种既不合设定也不合现实的关系。
#
# 分档只做两件事：
#   1. 亲近度**天花板**不同——女同学可以高到 0.95，男同学压在 0.30 以下（点头之交）；
#   2. 挑人时**权重**不同——同一个时段，女同学被抽到的概率显著高于男同学。
# 「用户」不受这一档限制：用户是主人 / 对话对象，本来就该是最亲近的那一条。

#: 亲近度上限：女同学 / 男同学 / 用户
CLOSENESS_CAP_FEMALE = 0.95
CLOSENESS_CAP_MALE = 0.30
CLOSENESS_CAP_USER = 0.97
#: 挑人时的性别权重（乘在权重上，不改亲近度本身）
GENDER_PICK_WEIGHT = {GENDER_FEMALE: 1.0, GENDER_MALE: 0.35}

#: 冲突升级冷却（小时）与和解冷却（小时）
ESCALATE_COOLDOWN_H = 6.0
RECONCILE_COOLDOWN_H = 12.0
#: 记载冷却标记的前缀
MARK_CONFLICT = "冲突@"
MARK_RECONCILE = "和解@"

#: 人情债每天淡化比例（半衰期约 28 天）
DEBT_DECAY = 0.965
#: 记恨在冲突里每天发酵的量
GRUDGE_FERMENT = {2: 0.020, 3: 0.026, 1: 0.008}
#: 没有冲突时记恨的自然消退（慢一点：记恨本来就比人情债耐久）
GRUDGE_DECAY = 0.97

#: 触发「升级」所需的记恨门槛。定 0.30 是实测出来的：0.42 在 90 天里一次都不触发，
#: 冲突机制会形同虚设；0.30 大约一个月能闹到一次，正好压在「偶发」的密度上。
ESCALATE_GRUDGE = 0.30

#: 各时段发生人际事件的概率
SLOT_CHANCE = {
    "class": 0.05, "break": 0.24, "meal": 0.18, "rest": 0.04,
    "study": 0.10, "free": 0.20, "sleep": 0.0,
}

#: 角色在某类时段是否「在场」（用于挑人）
#: 「用户」不在教室里：只在放学后、自由时段与午休出现（隔着手机 / 回到家）。
_ROLE_AFFINITY = {
    "class": ("同桌", "班长", "班主任", "隔壁班同学"),
    "study": ("同桌", "班长", "班主任"),
    "break": ("同桌", "死党", "隔壁班同学", "食堂阿姨", "宿管"),
    "meal": ("同桌", "死党", "食堂阿姨", "隔壁班同学"),
    "free": ("同桌", "死党", "宿管", "隔壁班同学", ROLE_USER),
    "rest": ("同桌", "妈妈", ROLE_USER),
    "sleep": ("妈妈",),
}

#: 角色基线亲密度（daily_drift 往这里回归）
_BASE_CLOSENESS = {
    "同桌": 0.55, "死党": 0.65, "班长": 0.42, "班主任": 0.30,
    "妈妈": 0.78, "隔壁班同学": 0.24, "食堂阿姨": 0.36, "宿管": 0.28,
    ROLE_USER: 0.90,          # 最亲近的那一条：漂移也往高位回归
}

#: 名单模板：前 5 个必选，后 3 个按种子抽 1~3 个，合计 6~8 人（用户另算，见 USER_SPEC）
#:
#: gender 不是装饰：它决定亲近上限与挑人权重（见 CLOSENESS_CAP_*）。
#: 主角是女生，所以同桌/死党/班长/班主任都设成女性（本来就该有几个能说心里话的人），
#: 只留一个「隔壁班同学」是男生——这位跟主角只能是点头之交，上限压在 0.30 以下。
_ROSTER_SPEC: Tuple[Dict[str, Any], ...] = (
    {"id": "deskmate", "role": "同桌", "gender": GENDER_FEMALE,
     "names": ("林小雨", "何佳", "周予安", "陈默", "许知远"),
     "closeness": 0.58, "debt": 0.12, "favor": 0.10},
    {"id": "buddy", "role": "死党", "gender": GENDER_FEMALE,
     "names": ("阿真", "小满", "乐子", "大橙", "泡泡"),
     "closeness": 0.65, "debt": 0.15},
    {"id": "monitor", "role": "班长", "gender": GENDER_FEMALE,
     "names": ("苏一诺", "程雨桐", "徐清", "郑玥"),
     "closeness": 0.42, "favor": 0.08},
    {"id": "teacher", "role": "班主任", "gender": GENDER_FEMALE,
     "names": ("王丽华", "李秀梅", "赵红", "陈静"),
     "closeness": 0.30, "favor": 0.22, "grudge": 0.05},
    {"id": "mom", "role": "妈妈", "gender": GENDER_FEMALE,
     "names": ("妈妈",), "closeness": 0.78, "favor": 0.45},
    {"id": "outsider", "role": "隔壁班同学", "gender": GENDER_MALE,
     "names": ("罗嘉", "沈亦然", "蒋一帆"),
     "closeness": 0.20},
    {"id": "auntie", "role": "食堂阿姨", "gender": GENDER_FEMALE,
     "names": ("张阿姨", "刘姨", "王阿姨"),
     "closeness": 0.36, "favor": 0.15},
    {"id": "warden", "role": "宿管", "gender": GENDER_FEMALE,
     "names": ("李阿姨", "孙阿姨", "周姨"),
     "closeness": 0.28, "grudge": 0.02, "boarding_only": True},
)

#: 「用户」这一条：不是同班同学，是正在跟她说话的这个人（主人 / 对话对象）。
#: 开局就最亲近（closeness 高）、偏爱也不低，但没有「欠债」也没有「记恨」——
#: 跟主人之间不该靠人情债维系。性别留空：用户是谁，不由推演替用户决定。
USER_SPEC: Dict[str, Any] = {
    "id": USER_NPC_ID, "role": ROLE_USER, "gender": "",
    "names": (USER_NPC_NAME,),
    "closeness": 0.92, "debt": 0.0, "grudge": 0.0, "favor": 0.30,
}

#: 互动模板。roles=None 表示谁都能触发；w 是相对权重（越小越少见）
_INTERACTIONS: Tuple[Dict[str, Any], ...] = (
    {"key": "borrow_homework", "roles": ("同桌", "班长", "死党"), "w": 1.6,
     "valence": 0.10, "debt": 0.10, "closeness": 0.02,
     "texts": ("找{n}借了作业抄", "{n}把作业推过来让我对着改"),
     # 在家只能隔着手机问，不能「推过来」
     "home_texts": ("找{n}要了作业的照片，照着抄了一遍",
                    "{n}把答案拍过来，我自己对着改")},
    {"key": "lend_money", "roles": ("死党", "同桌"), "w": 0.8,
     "valence": 0.05, "debt": 0.18, "money": 20.0, "mood": 0.03,
     "texts": ("{n}借我二十块，说下周还", "跟{n}借了二十块买练习册"),
     "home_texts": ("{n}转账过来二十块，说下周还", "{n}发红包过来，说买练习册不够再讲")},
    {"key": "help_out", "roles": ("同桌", "班长", "死党", "食堂阿姨"), "w": 1.2,
     "valence": 0.15, "debt": -0.08, "closeness": 0.03, "mood": 0.04,
     "texts": ("帮{n}带了一份饭", "{n}有事，替{g}值了一次日"),
     "home_texts": ("帮{n}把作业拍了一遍", "{n}有事，我替{g}在群里说了一声")},
    {"key": "chat", "roles": None, "w": 2.4,
     "valence": 0.12, "closeness": 0.02, "mood": 0.05,
     # 不写「课间」：这条可能在放学后/周末（在家）触发，写死就穿帮了
     "texts": ("跟{n}闲扯了几句", "{n}过来说了两句话"),
     "home_texts": ("跟{n}在微信上聊了几句", "{n}发消息过来，聊到忘了时间")},
    {"key": "favored", "roles": ("班主任", "妈妈"), "w": 1.0,
     "valence": 0.22, "favor": 0.08, "closeness": 0.02, "mood": 0.05,
     "texts": ("{n}在别人面前夸了我一句", "{n}说这次比上次有进步")},
    {"key": "compared", "roles": ("班长", "班主任", "妈妈", "隔壁班同学"), "w": 1.2,
     "valence": -0.30, "grudge": 0.06, "closeness": -0.02, "stress": 0.05,
     "texts": ("{n}又拿我跟别人比", "{n}说你看人家怎么怎么样")},
    {"key": "betrayed", "roles": ("同桌", "死党", "班长"), "w": 0.35,
     "valence": -0.50, "grudge": 0.12, "closeness": -0.08, "stress": 0.08,
     "texts": ("{n}把我说的话传出去了", "{n}出事的时候把责任推到我身上")},
    {"key": "asked_score", "roles": ("妈妈", "班主任"), "w": 0.9,
     "valence": -0.15, "stress": 0.05, "grudge": 0.02,
     "texts": ("{n}打电话来问最近成绩", "{n}问了一句月考怎么样")},
)

#: 跟「用户」的互动：只有用户这一条会触发。没有暧昧、没有肢体，全是说话。
#: 为什么单独列：用户的 role 是「用户」不是同学，塞进 _INTERACTIONS 的 roles 里
#: 会让「借作业」「出卖」这类同学间的事也落到用户头上，串味。
_USER_INTERACTIONS: Tuple[Dict[str, Any], ...] = (
    {"key": "user_chat", "roles": (ROLE_USER,), "w": 2.6,
     "valence": 0.20, "closeness": 0.015, "mood": 0.06,
     "texts": ("{n}问我今天怎么样，我说还行", "跟{n}说了两句，一天里最松的一会儿",
               "熄灯前跟{n}聊了几句，说完才想起作业还没写完")},
    {"key": "user_praise", "roles": (ROLE_USER,), "w": 1.5,
     "valence": 0.32, "favor": 0.05, "closeness": 0.02, "mood": 0.08,
     "texts": ("{n}夸了我一句，我嘴上说没有，心里挺高兴",
               "{n}说我这阵子比自己想的有进步")},
    {"key": "user_comfort", "roles": (ROLE_USER,), "w": 1.1,
     "valence": 0.26, "closeness": 0.02, "mood": 0.07, "stress": -0.03,
     "texts": ("{n}说考差了也没关系，下次再来", "{n}让我别跟自己较劲，我嗯了一声")},
    {"key": "user_ask_score", "roles": (ROLE_USER,), "w": 0.9,
     "valence": -0.12, "stress": 0.02, "closeness": 0.01,
     "texts": ("{n}问月考多少分，我说完就没再说话", "{n}问起考试，我把卷子折起来塞进抽屉")},
)

#: 负面互动（可能触发冲突升级）
_NEGATIVE_KEYS = ("compared", "betrayed", "asked_score")

#: 抽样池：同学间的互动 + 只有用户能触发的互动
_ALL_INTERACTIONS: Tuple[Dict[str, Any], ...] = _INTERACTIONS + _USER_INTERACTIONS

#: 冲突四级的话术：(文本, valence)
_LEVEL_TEXT: Dict[int, Tuple[str, float]] = {
    1: ("跟{n}之间有点别扭，说话都绕着走", -0.30),
    2: ("跟{n}彻底冷战了，一天没搭话", -0.55),
    3: ("跟{n}把话摊开了，当场吵了一架", -0.75),
}


# ---------------------------------------------------------------- 小工具

def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return lo
    if v != v:
        return lo
    return max(lo, min(hi, v))


def _now_dt(state: WorldState) -> datetime:
    stamp = str(getattr(getattr(state, "meta", None), "last_tick", "") or "")
    if stamp:
        try:
            return datetime.fromisoformat(stamp)
        except ValueError:
            pass
    return datetime.now().replace(microsecond=0)


def _find(state: WorldState, npc_id: str) -> Optional[NPCState]:
    for npc in getattr(state, "npcs", []) or []:
        if npc.id == npc_id:
            return npc
    return None


def closeness_cap(npc: NPCState) -> float:
    """这一条关系能长到多亲近。

    女同学可以很亲近，男同学只到「点头之交」——主角是女生，这一档必须硬。
    「用户」单独一档（最亲近、但不封顶得比女同学低）。
    性别未知（老存档）按女同学算，不做无理由的降级。
    """
    if is_user_npc(npc):
        return CLOSENESS_CAP_USER
    if normalize_gender(getattr(npc, "gender", "")) == GENDER_MALE:
        return CLOSENESS_CAP_MALE
    return CLOSENESS_CAP_FEMALE


def cap_closeness(npc: NPCState, value: float) -> float:
    """夹到 [0, 该关系自己的上限]。所有改亲近度的地方都要过这一道。"""
    return min(closeness_cap(npc), _clamp(value))


def _gender_weight(npc: NPCState) -> float:
    """挑人时的性别权重：男同学只做普通同学，被抽到的概率显著低。"""
    if is_user_npc(npc):
        return 1.0
    return GENDER_PICK_WEIGHT.get(normalize_gender(getattr(npc, "gender", "")), 0.8)


def _parse_dt(text: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def _last_mark(npc: NPCState, prefix: str) -> Optional[datetime]:
    latest: Optional[datetime] = None
    for note in list(getattr(npc, "memory", []) or []):
        note = str(note)
        if not note.startswith(prefix) or "@" not in note:
            continue
        dt = _parse_dt(note.split("@", 1)[1])
        if dt is not None and (latest is None or dt > latest):
            latest = dt
    return latest


def _cooldown_ok(state: WorldState, npc: NPCState, prefix: str, hours: float) -> bool:
    """距上次同类变化是否已过冷却。"""
    last = _last_mark(npc, prefix)
    if last is None:
        return True
    return (_now_dt(state) - last) >= timedelta(hours=hours)


def _touch(state: WorldState, npc: NPCState, note: str, limit: int = 8) -> None:
    """写关系流水。

    刻意**不用** `NPCState.touch()`：它内部调 `models.now_iso()` 写的是墙钟时间，
    两次独立进程推演同一 seed 会得到不同的 `last_interact`，直接破坏
    「同 seed 状态 JSON 逐字节一致」这条验收。这里统一用仿真时刻。
    """
    if note:
        npc.memory.append(note)
        if len(npc.memory) > limit:
            del npc.memory[: len(npc.memory) - limit]
    npc.last_interact = _now_dt(state).replace(microsecond=0).isoformat()


def _mk(state: WorldState, kind: str, text: str, valence: float,
        tags: Sequence[str], meta: Dict[str, Any], npc: Optional[NPCState],
        weight: float = 1.0, slot: str = "relation") -> LifeEvent:
    return LifeEvent(
        at=_now_dt(state).replace(microsecond=0).isoformat(),
        slot=slot, kind=kind,
        actors=[npc.name] if npc is not None else [],
        valence=_clamp(valence, -1.0, 1.0), text=text,
        tags=list(tags), meta=dict(meta), weight=float(weight),
    )


# ---------------------------------------------------------------- 名单

def _npc_from_spec(spec: Dict[str, Any], r: random.Random) -> NPCState:
    """按模板建一条关系。名字、性别、初始四维都在模板里。"""
    names = tuple(spec.get("names") or ("同学",))
    npc = NPCState(
        id=str(spec["id"]), name=str(names[r.randrange(len(names))]),
        role=str(spec["role"]),
        gender=normalize_gender(spec.get("gender")),
        closeness=0.0,
        debt=_clamp(spec.get("debt", 0.0)),
        grudge=_clamp(spec.get("grudge", 0.0)),
        favor=_clamp(spec.get("favor", 0.0)),
        conflict_level=0,
    )
    # 初始亲近度也得过性别上限：男同学开局就不该是「很亲」的样子
    npc.closeness = cap_closeness(npc, _clamp(spec.get("closeness", 0.40)))
    return npc


def _mk_user_npc() -> NPCState:
    """「用户」这一条：id 固定 user，永远最亲近，也永远不闹僵。"""
    spec = USER_SPEC
    return NPCState(
        id=USER_NPC_ID, name=str(spec["names"][0]), role=str(spec["role"]),
        gender=normalize_gender(spec.get("gender")),
        closeness=_clamp(spec.get("closeness", 0.92)),
        debt=_clamp(spec.get("debt", 0.0)),
        grudge=_clamp(spec.get("grudge", 0.0)),
        favor=_clamp(spec.get("favor", 0.30)),
        conflict_level=0,
    )


def ensure_roster(state: WorldState, seed: int) -> None:
    """首次生成 NPC 名单；已有名单就只补缺失的人，不重排、不重置数值。

    「用户」条目单独处理：它不是名单里抽出来的第 6~8 个人，而是**每一个存档都要有**
    的那一条。所以哪怕名单已经齐了，缺用户也会补上（老存档升级路径靠这一条）。
    放在列表最前面：关系列表里最亲近的人排第一。
    """
    existing = set()
    for npc in getattr(state, "npcs", []) or []:
        existing.add(npc.id)

    mandatory = _ROSTER_SPEC[:5]
    complete = all(spec["id"] in existing for spec in mandatory) and len(existing) >= 6
    if not complete:
        r = rng_for(int(seed), "roster")
        # 宿管只在住宿档出现：走读生名单里凭空多一个「宿管」，
        # 等于替她安排了她根本没住过的宿舍。
        boarding = clock.is_boarding(getattr(state.meta, "difficulty", ""))
        optional = [s for s in _ROSTER_SPEC[5:]
                    if not s.get("boarding_only") or boarding]
        r.shuffle(optional)
        extra = 1 + r.randrange(len(optional))       # 1..3 个，合计 6..8 人
        picks = list(mandatory) + optional[:extra]

        for spec in picks:
            if spec["id"] in existing:
                continue
            npc = _npc_from_spec(spec, r)
            state.npcs.append(npc)
            existing.add(npc.id)

    if USER_NPC_ID not in existing:
        state.npcs.insert(0, _mk_user_npc())


# ---------------------------------------------------------------- 时段抽样

def maybe_event(state: WorldState, slot: Any, subject: Optional[str],
                r: Optional[random.Random] = None, *,
                at_home: bool = False) -> List[LifeEvent]:
    """抽样一条人际互动。只改关系与 needs，不做 IO。

    at_home：这一格她不在学校（放学后在家 / 周末）。选文案时要避开
    「推过来」「替我值日」「下课去小卖部」这类只在学校成立的写法。
    """
    seed = int(getattr(getattr(state, "meta", None), "seed", 0) or 0)
    ensure_roster(state, seed)
    if r is None:
        r = rng_for(seed, "relations", str(getattr(slot, "id", "")))

    kind = str(getattr(slot, "kind", "") or "")
    p = SLOT_CHANCE.get(kind, 0.06)
    if p <= 0 or not chance(r, p):
        return []
    if not state.npcs:
        return []

    npc = _pick_npc(state, kind, r)
    if npc is None:
        return []
    inter = _pick_interaction(npc, r, state=state)
    if inter is None:
        return []

    events = [_apply_interaction(state, npc, inter, r, at_home=at_home,
                                slot_id=str(getattr(slot, "id", "")))]
    # 负面互动 + 记恨已高 → 冲突升级（带冷却）
    if (inter["key"] in _NEGATIVE_KEYS and npc.grudge >= ESCALATE_GRUDGE
            and npc.conflict_level < 3
            and _cooldown_ok(state, npc, MARK_CONFLICT, ESCALATE_COOLDOWN_H)):
        events.append(escalate(state, npc.id, r))
    # 正面互动 + 正在闹矛盾 → 有机会给个台阶（和解）
    elif (inter["valence"] > 0 and npc.conflict_level > 0
          and _cooldown_ok(state, npc, MARK_RECONCILE, RECONCILE_COOLDOWN_H)):
        if chance(r, _clamp(0.30 + 0.25 * npc.closeness)):
            events.append(reconcile(state, npc.id, r))
    return events


def _pick_npc(state: WorldState, slot_kind: str, r: random.Random) -> Optional[NPCState]:
    affin = _ROLE_AFFINITY.get(slot_kind, ())
    pairs: List[Tuple[NPCState, float]] = []
    for npc in state.npcs:
        w = 0.25 + _clamp(npc.closeness)
        if npc.role in affin:
            w += 1.1
        if npc.conflict_level >= 3:
            w *= 0.25        # 摊牌之后基本不来往
        elif npc.conflict_level == 2:
            w *= 0.45
        # 性别加权：主角是女生，日常能说上话的多是女同学；男同学只做点头之交
        w *= _gender_weight(npc)
        pairs.append((npc, w))
    if not pairs:
        return None
    return weighted(r, pairs)


def _pick_interaction(npc: NPCState, r: random.Random,
                       state: Optional[WorldState] = None) -> Optional[Dict[str, Any]]:
    pairs: List[Tuple[Dict[str, Any], float]] = []
    for item in _ALL_INTERACTIONS:
        roles = item.get("roles")
        if roles is not None and npc.role not in roles:
            continue
        w = float(item.get("w", 1.0))
        # 记恨高的人更容易被比较/出卖；亲近的人更容易互相帮忙
        if item["key"] in _NEGATIVE_KEYS:
            w *= 1.0 + 1.5 * npc.grudge
        if item["key"] in ("help_out", "borrow_homework", "chat"):
            w *= 0.6 + 1.2 * npc.closeness
        if state is not None:
            w *= game_flavor.trait_weight(state, npc, item["key"] in _NEGATIVE_KEYS)
        pairs.append((item, w))
    if not pairs:
        return None
    return weighted(r, pairs)


def _apply_interaction(state: WorldState, npc: NPCState, inter: Dict[str, Any],
                       r: random.Random, *, at_home: bool = False,
                       slot_id: str = "relation") -> LifeEvent:
    n = state.needs
    texts = tuple(inter.get("texts", ("{n}过来搭了句话",)))
    if at_home and inter.get("home_texts"):
        texts = tuple(inter["home_texts"])
    # {g} = 这个人的第三人称：同桌/死党现在是女生，写死「他」会当场出错人
    text = texts[r.randrange(len(texts))].format(n=npc.name, g=pronoun_of(npc.gender, ""))
    parent_style: Optional[Dict[str, Any]] = None
    if at_home and npc.role == "妈妈":
        line = game_flavor.parent_line(state, inter["key"], r)
        if line:
            text = "%s：%s" % (npc.name, line)
            parent_style = game_flavor.parent_style(state)

    npc.debt = _clamp(npc.debt + float(inter.get("debt", 0.0)))
    npc.closeness = cap_closeness(npc, npc.closeness + float(inter.get("closeness", 0.0)))
    npc.grudge = _clamp(npc.grudge + float(inter.get("grudge", 0.0)))
    npc.favor = _clamp(npc.favor + float(inter.get("favor", 0.0)))
    if inter.get("money"):
        n.money = round(max(0.0, float(n.money) + float(inter["money"])), 2)
    if inter.get("stress"):
        n.stress = _clamp(n.stress + float(inter["stress"]))
    if inter.get("mood"):
        n.mood = _clamp(n.mood + float(inter["mood"]))
    valence = float(inter.get("valence", 0.0))
    n.mood = _clamp(n.mood + valence * 0.05)

    _touch(state, npc, "%s@%s" % (inter["key"], _now_dt(state).isoformat()))
    meta = {"npc": npc.id, "role": npc.role, "gender": npc.gender,
            "interaction": inter["key"],
            "debt": round(npc.debt, 3), "conflict_level": npc.conflict_level}
    trait = game_flavor.trait_of(state, npc)
    if trait.get("name"):
        meta["trait"] = trait["name"]
    if parent_style is not None:
        meta["parent_style"] = parent_style["name"]
    if at_home:
        meta["home"] = True
    return _mk(state, "人际", text, valence,
               ["人际", inter["key"]], meta,
               npc, weight=1.0 if abs(valence) < 0.4 else 1.4, slot=slot_id)


# ---------------------------------------------------------------- 升级 / 和解

def escalate(state: WorldState, npc_id: str, r: Optional[random.Random] = None) -> LifeEvent:
    """冲突升级一级（0 平和 → 1 别扭 → 2 冷战 → 3 摊牌）。

    触发条件：冲突等级 < 3；冷却（6 小时）已过。
    到顶或冷却中不报错，返回一条说明现状的事件（meta 里标 `blocked`）。
    """
    npc = _find(state, npc_id)
    if npc is None:
        return _mk(state, "人际", "想不起这个人是谁了", 0.0,
                   ["人际", "关系"], {"npc": npc_id, "blocked": "unknown_npc"}, None, 0.4)
    if npc.conflict_level >= 3:
        return _mk(state, "人际", "跟%s还是那副僵样子，谁也没先低头" % npc.name, -0.30,
                   ["人际", "关系", "冲突"],
                   {"npc": npc.id, "conflict_level": 3, "blocked": "max_level"}, npc, 0.8)
    if not _cooldown_ok(state, npc, MARK_CONFLICT, ESCALATE_COOLDOWN_H):
        return _mk(state, "人际", "心里还堵着一口气，没到说话的时候", -0.15,
                   ["人际", "关系"],
                   {"npc": npc.id, "conflict_level": npc.conflict_level,
                    "blocked": "cooldown"}, npc, 0.6)

    npc.conflict_level = min(3, int(npc.conflict_level) + 1)
    npc.grudge = _clamp(npc.grudge + 0.08)
    npc.closeness = cap_closeness(npc, npc.closeness - 0.07)
    npc.favor = _clamp(npc.favor - 0.05)
    state.needs.mood = _clamp(state.needs.mood - 0.06)
    state.needs.stress = _clamp(state.needs.stress + 0.05)
    _touch(state, npc, "%s%s" % (MARK_CONFLICT, _now_dt(state).isoformat()))

    tpl, valence = _LEVEL_TEXT[npc.conflict_level]
    return _mk(state, "人际", tpl.format(n=npc.name), valence,
               ["人际", "关系", "冲突"],
               {"npc": npc.id, "conflict_level": npc.conflict_level,
                "grudge": round(npc.grudge, 3)}, npc, 1.5)


def reconcile(state: WorldState, npc_id: str, r: Optional[random.Random] = None) -> LifeEvent:
    """和解：冲突等级降一级。成功率看亲近/偏爱/人情债，记恨会拖后腿。

    触发条件：冲突等级 > 0；冷却（12 小时）已过。失败也会进冷却（试过没成）。
    """
    seed = int(getattr(getattr(state, "meta", None), "seed", 0) or 0)
    if r is None:
        r = rng_for(seed, "reconcile", npc_id, _now_dt(state).isoformat())

    npc = _find(state, npc_id)
    if npc is None:
        return _mk(state, "人际", "想不起这个人是谁了", 0.0,
                   ["人际", "关系"], {"npc": npc_id, "blocked": "unknown_npc"}, None, 0.4)
    if npc.conflict_level <= 0:
        return _mk(state, "人际", "跟%s本来也没闹僵" % npc.name, 0.05,
                   ["人际", "关系"],
                   {"npc": npc.id, "conflict_level": 0, "blocked": "no_conflict"}, npc, 0.4)
    if not _cooldown_ok(state, npc, MARK_RECONCILE, RECONCILE_COOLDOWN_H):
        return _mk(state, "人际", "还在冷战，谁也没先开口", -0.05,
                   ["人际", "关系"],
                   {"npc": npc.id, "conflict_level": npc.conflict_level,
                    "blocked": "cooldown"}, npc, 0.6)

    prob = _clamp(0.30 + 0.40 * npc.closeness + 0.25 * npc.favor
                  + 0.20 * npc.debt - 0.55 * npc.grudge)
    if not chance(r, prob):
        npc.grudge = _clamp(npc.grudge + 0.02)
        _touch(state, npc, "%s%s" % (MARK_RECONCILE, _now_dt(state).isoformat()))
        return _mk(state, "人际", "想跟%s搭句话，对方没接住" % npc.name, -0.10,
                   ["人际", "关系"],
                   {"npc": npc.id, "conflict_level": npc.conflict_level,
                    "blocked": "failed", "prob": round(prob, 3)}, npc, 0.8)

    npc.conflict_level = max(0, int(npc.conflict_level) - 1)
    npc.grudge = _clamp(npc.grudge - 0.12)
    npc.closeness = cap_closeness(npc, npc.closeness + 0.05)
    npc.favor = _clamp(npc.favor + 0.02)
    state.needs.mood = _clamp(state.needs.mood + 0.05)
    state.needs.stress = _clamp(state.needs.stress - 0.04)
    _touch(state, npc, "%s%s" % (MARK_RECONCILE, _now_dt(state).isoformat()))
    return _mk(state, "人际", "跟%s把话说明白了，冷战算是过去了" % npc.name, 0.42,
               ["人际", "关系", "和解"],
               {"npc": npc.id, "conflict_level": npc.conflict_level,
                "grudge": round(npc.grudge, 3)}, npc, 1.4)


# ---------------------------------------------------------------- 用户
#
# 「用户」是关系网里的一条，不是旁白里的一个词：有四维、能被事件改、
# 会出现在 WebUI 的关系列表里。下面三个函数是给别的模块用的接口。

#: 考完试跟用户汇报的三种口气（退步 / 进步 / 持平）
_EXAM_TALK: Dict[str, Tuple[str, ...]] = {
    "down": ("跟{n}说了这次月考退步，说完心里反倒松一点",
             "把成绩发给{n}，又补了一句「别安慰我」"),
    "up": ("跟{n}报了这次的进步，尾音都翘起来",
           "第一个想到要告诉的人是{n}"),
    "flat": ("跟{n}说这次跟上次差不多，没什么好讲的",),
}


def user_npc(state: WorldState) -> Optional[NPCState]:
    """拿到「用户」那一条；老存档里没有就现建一条（幂等）。"""
    user = _find(state, USER_NPC_ID)
    if user is not None:
        return user
    ensure_roster(state, int(getattr(getattr(state, "meta", None), "seed", 0) or 0))
    return _find(state, USER_NPC_ID)


def user_event(state: WorldState, key: str = "user_praise",
               r: Optional[random.Random] = None) -> List[LifeEvent]:
    """让用户主动做一件事：夸她一句、问她今天怎么样。

    key 取 _USER_INTERACTIONS 里的键，认不出来就退回第一条（说话）。
    别的模块（制度奖励、用户点了按钮）可以直接调它，走的是同一套四维更新。
    """
    user = user_npc(state)
    if user is None:
        return []
    inter = next((i for i in _USER_INTERACTIONS if i["key"] == str(key)), None)
    if inter is None:
        inter = _USER_INTERACTIONS[0]
    if r is None:
        seed = int(getattr(getattr(state, "meta", None), "seed", 0) or 0)
        r = rng_for(seed, "user", str(inter["key"]), _now_dt(state).isoformat())
    return [_apply_interaction(state, user, inter, r)]


def exam_talk(state: WorldState, exam: Any = None,
              r: Optional[random.Random] = None) -> List[LifeEvent]:
    """考完试会跟用户说一句（考砸了尤其会说）。

    这是「她考砸了会和用户说」的落点：由 sim/rules.py 在成绩结算后调用，
    效果与普通互动一致——写进用户的 memory、改亲近/偏爱、改我的心情。
    已结算过的同一场考试只汇报一次（靠 memory 里的「考试汇报@<at>」去重）。
    """
    user = user_npc(state)
    if user is None:
        return []
    if exam is None:
        exams = list(getattr(state, "exams", None) or [])
        exam = exams[-1] if exams else None
    if exam is None:
        return []

    mark = "考试汇报@%s" % str(getattr(exam, "at", "") or "")
    if any(str(note) == mark for note in list(user.memory or [])):
        return []                                  # 同一场考试只汇报一次

    delta = int(getattr(exam, "rank_delta", 0) or 0)
    key = "up" if delta > 0 else ("down" if delta < 0 else "flat")

    if r is None:
        seed = int(getattr(getattr(state, "meta", None), "seed", 0) or 0)
        r = rng_for(seed, "exam_talk", str(getattr(exam, "at", "")))
    text = _EXAM_TALK[key][r.randrange(len(_EXAM_TALK[key]))].format(n=user.name)

    valence = {"up": 0.34, "down": -0.16, "flat": 0.02}[key]
    user.closeness = cap_closeness(user, user.closeness + 0.01)
    user.favor = _clamp(user.favor + (0.01 if key == "up" else 0.0))
    needs = getattr(state, "needs", None)
    if needs is not None:
        needs.mood = _clamp(needs.mood + (0.03 if key == "up" else (-0.01 if key == "down" else 0.0)))
        if key == "down":
            needs.stress = _clamp(needs.stress - 0.02)   # 说出来能松一点
    _touch(state, user, mark, limit=8)
    return [_mk(state, "人际", text, valence,
                ["人际", "用户", "月考", key],
                {"npc": user.id, "role": user.role, "gender": user.gender,
                 "interaction": "exam_talk", "exam": str(getattr(exam, "name", "")),
                 "rank": int(getattr(exam, "rank", 0) or 0),
                 "rank_delta": delta, "closeness": round(user.closeness, 3)},
                user, 1.25)]


def relation_snapshot(state: WorldState) -> List[Dict[str, Any]]:
    """关系列表快照（WebUI 与别的模块共用）：谁的、什么关系、性别、四维。"""
    ensure_roster(state, int(getattr(getattr(state, "meta", None), "seed", 0) or 0))
    out: List[Dict[str, Any]] = []
    for npc in list(getattr(state, "npcs", None) or []):
        trait = game_flavor.trait_of(state, npc)
        out.append({
            "id": npc.id, "name": npc.name, "role": npc.role,
            "gender": npc.gender, "is_user": is_user_npc(npc),
            "pronoun": pronoun_of(npc.gender, self_pronoun_default(npc)),
            "closeness": round(float(npc.closeness), 3),
            "debt": round(float(npc.debt), 3),
            "grudge": round(float(npc.grudge), 3),
            "favor": round(float(npc.favor), 3),
            "conflict_level": int(npc.conflict_level),
            "closeness_cap": round(closeness_cap(npc), 3),
            "last_interact": npc.last_interact,
            "trait": trait.get("name", ""),
            "trait_note": trait.get("desc", ""),
        })
    return out


def self_pronoun_default(npc: NPCState) -> str:
    """性别不明时的称呼：用户用「你」，其余按名字说话（不带「他」）。"""
    return "你" if is_user_npc(npc) else ""


# ---------------------------------------------------------------- 日结漂移

def daily_drift(state: WorldState, r: random.Random) -> None:
    """关系网每天漂一次：债淡化、记恨发酵、偏爱变淡、冷战可能自然降温。"""
    for npc in getattr(state, "npcs", []) or []:
        npc.debt = _clamp(npc.debt * DEBT_DECAY)          # 人情债随时间淡化
        npc.favor = _clamp(npc.favor * 0.985)             # 偏爱会淡（老师换新人疼）

        level = int(npc.conflict_level)
        if level in GRUDGE_FERMENT:
            npc.grudge = _clamp(npc.grudge + GRUDGE_FERMENT[level])   # 记恨发酵
        else:
            npc.grudge = _clamp(npc.grudge * GRUDGE_DECAY)

        base = _BASE_CLOSENESS.get(npc.role, 0.40)
        base = min(base, closeness_cap(npc))       # 回归目标也得受性别上限管
        npc.closeness = cap_closeness(npc, npc.closeness + (base - npc.closeness) * 0.02)

        # 冷战久了有台阶可下：记恨降到低位 + 距上次升级满一天 → 有概率降一级
        if level > 0 and npc.grudge < 0.30 and chance(r, 0.20) \
                and _cooldown_ok(state, npc, MARK_CONFLICT, 24.0):
            npc.conflict_level = max(0, level - 1)
            _touch(state, npc, "降温@%s" % _now_dt(state).isoformat())


__all__ = [
    "ESCALATE_COOLDOWN_H", "RECONCILE_COOLDOWN_H", "MARK_CONFLICT", "MARK_RECONCILE",
    "CLOSENESS_CAP_FEMALE", "CLOSENESS_CAP_MALE", "CLOSENESS_CAP_USER",
    "GENDER_PICK_WEIGHT", "USER_SPEC",
    "ensure_roster", "maybe_event", "daily_drift", "escalate", "reconcile",
    "user_npc", "user_event", "exam_talk", "relation_snapshot",
    "closeness_cap", "cap_closeness",
]
