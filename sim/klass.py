# -*- coding: utf-8 -*-
"""sim/klass.py —— 班级社会：50 人的班、岗位、值日轮值、班会与大扫除

为什么要有这个模块：core/events.py 只写「我」一个人的处境（听没听懂、困不困），
可一间真实的教室里，一半的事是**别人做出来的**——班长把我的名字记进纪律本、
网管在讲台上切屏把投影搞崩、科代表催作业催到第三遍、搞笑担当把全班逗笑然后
自己站到下课。这一层「别人」以及他们干的事，就是这个文件。

四条硬约定：

1. **学号与职务在首次建班时定死**，之后永不变化。值日轮值按学号走，
   一旦有人换号，上周的值日表就对不上了。
2. **学号是洗牌分配的**，不是创建顺序——否则「学号」就退化成名单序号，
   谁排前面谁先扫地，一眼看穿。
3. 全模块随机只吃注入的 rng（core/rng.py），同 seed 建出来的班逐字节一致，
   离线补算与当初实时算才对得上。
4. 事件数值效果只写进 LifeEvent.meta（mood/stress/focus…），由引擎统一落地。
   本模块不直接改 needs：两处都改会叠算两次。

事件原型的写法照 core/events.py 的路子：**权重是数据**。加一个岗位新事件＝
在 _PROTOS 里加一条 dict，不动算法。
"""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 包内加载优先；单测/冒烟把插件目录放进 sys.path 时退回绝对导入
try:
    from ..core.models import (
        DIFFICULTY_HARD, GENDER_FEMALE, GENDER_MALE, SELF_GENDER,
        Classmate, LifeEvent, WorldState, normalize_gender, pronoun_of,
    )
    from ..core.rng import chance, choice, jitter, rng_for, sample_k, weighted
    from .relations import CLOSENESS_CAP_FEMALE, CLOSENESS_CAP_MALE
except ImportError:  # pragma: no cover - 单测/冒烟以插件目录为根
    from core.models import (
        DIFFICULTY_HARD, GENDER_FEMALE, GENDER_MALE, SELF_GENDER,
        Classmate, LifeEvent, WorldState, normalize_gender, pronoun_of,
    )
    from core.rng import chance, choice, jitter, rng_for, sample_k, weighted
    from sim.relations import CLOSENESS_CAP_FEMALE, CLOSENESS_CAP_MALE


# ================================================================ 一、常量

CLASS_SIZE = 50

#: 全班男女比例（含「我」）。普通高中文科倾向的班里略偏女，参考 26:24。
#: 「我」（麦麦）固定算在女生里——这是设定，不是抽签结果。
FEMALE_COUNT = 26
MALE_COUNT = CLASS_SIZE - FEMALE_COUNT

#: 性别不明（老存档）时代替第三人称用的词。给空串会出现「替值了一次日」这种破句，
#: 写「他」又会错人——「对方」两头都不犯。
UNKNOWN_PRONOUN = "对方"

#: 亲近度上限按性别分档（与 sim/relations.py 同一套数）。
#: 男同学只到「普通同学」：同班、会说话、但不会走到亲近那一档。
CLASSMATE_CLOSENESS_CAP_FEMALE = CLOSENESS_CAP_FEMALE
CLASSMATE_CLOSENESS_CAP_MALE = CLOSENESS_CAP_MALE

#: 值日：每天几个人、周几排、从哪天开始轮
DUTY_PER_DAY = 2
#: 轮值锚点刻意写死成一个周一（2026-01-05）。用「锚点 + 已过值班日数」算指针，
#: 而不是存一个游标：存游标的话，一旦某天没结算（离线、崩溃），轮值就错位；
#: 由日期纯函数算出来，任何一天都能独立算出当天是谁，跨周跨月都不会断。
DUTY_EPOCH = date(2026, 1, 5)
#: 周五不排值日：那天是全员大扫除，两个人扫一栋楼不现实。
BIG_CLEANING_WEEKDAY = 4
#: 周一班会、周五大扫除都落在第七节（16:20-17:05，见 core/clock.py）
MEETING_WEEKDAY = 0

DUTY_WEEKDAYS = (0, 1, 2, 3)          # 周一到周四
DUTY_WEEKDAYS_HARD = (0, 1, 2, 3, 5)  # 困难档周六也上课，值日照排

# ---------------------------------------------------------------- 职务

ROLE_MONITOR = "班长"
ROLE_STUDY = "学习委员"
ROLE_LIFE = "生活委员"
ROLE_REP = "科代表"
ROLE_NET = "网管"
ROLE_HUMOR = "搞笑担当"
ROLE_NORMAL = "同学"

#: 九个科代表。体育/音乐/美术/信息没有科代表——副科收作业这件事本身就不存在。
REP_SUBJECTS: Tuple[str, ...] = ("语文", "数学", "英语", "物理", "化学", "生物", "政治", "历史", "地理")

#: 网管的两种人格（建班时定死，见 Classmate.style）
NET_QUIET = "quiet"
NET_SHOWOFF = "showoff"
#: 搞笑担当的人格标记
HUMOR_STYLE = "humor"

#: 「我」在名单里的标记：Classmate 没有 is_self 字段（数据契约不归本模块改），
#: 所以用 note 打一个固定标记。只有本模块写 note，读回来不会认错人。
SELF_NOTE = "本人"
SELF_LABEL = "我"


def is_self(cm: Classmate) -> bool:
    """这个节点是不是「我」。"""
    return str(getattr(cm, "note", "") or "") == SELF_NOTE


# ================================================================ 二、名字

#: 常见姓氏（够生成 50 个不重名的同班同学）
_SURNAMES: Tuple[str, ...] = (
    "王", "李", "张", "刘", "陈", "杨", "黄", "赵", "吴", "周",
    "徐", "孙", "马", "朱", "胡", "郭", "何", "高", "罗", "梁",
    "宋", "唐", "韩", "冯", "邓", "曹", "彭", "曾", "萧", "田",
    "董", "潘", "袁", "蒋", "蔡", "余", "杜", "叶", "魏", "吕",
    "丁", "任", "姚", "卢", "姜", "崔", "钟", "谭", "范", "金",
)

#: 单字名 / 双字名，**按性别分池**。分池不是为了文雅，是因为名字是最显眼的性别线索：
#: 一个叫「张涛」的女生、一个叫「李梦洁」的男生都会让读者瞬间出戏。
_GIVEN_F: Tuple[str, ...] = (
    "婷", "琳", "琪", "萌", "悦", "珂", "琰", "冉", "静", "倩",
)
_GIVEN_M: Tuple[str, ...] = (
    "涛", "磊", "强", "洋", "勇", "杰", "宇", "鑫", "阳", "宁",
)

_GIVEN2_F: Tuple[str, ...] = (
    "子涵", "欣怡", "嘉怡", "书瑶", "欣然", "若曦", "雨萱", "梦洁",
    "诗雨", "语晨", "心怡", "思琪",
)
_GIVEN2_M: Tuple[str, ...] = (
    "浩然", "思远", "一鸣", "宇轩", "博文", "嘉懿", "禹辰", "泽楷",
    "天沐", "文博", "子航", "修远",
)

_GIVEN_BY_GENDER: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    GENDER_FEMALE: (_GIVEN_F, _GIVEN2_F),
    GENDER_MALE: (_GIVEN_M, _GIVEN2_M),
}


def _reserved_names() -> frozenset:
    """与别的模块撞名会让人分不清「这是同一个楼里的谁」。

    直接从 sim/relations.py 的名单模板里取，而不是再抄一份：
    那边改了名单，这里自动跟上，不会静默失配（以前是手抄的，差点就漏）。
    """
    names = {"麦麦"}
    try:
        from . import relations as _rel
    except ImportError:  # pragma: no cover - 单测以插件目录为根
        from sim import relations as _rel
    for spec in getattr(_rel, "_ROSTER_SPEC", ()) + (getattr(_rel, "USER_SPEC", {}),):
        for name in tuple(spec.get("names") or ()):
            names.add(str(name))
    return frozenset(names)


#: 预留名单（关系网 NPC 的名字 + 我自己的名字）。建班时这些名字一律不许发出去。
RESERVED_NAMES: frozenset = _reserved_names()


def _make_names(r: random.Random, count: int, banned: Sequence[str] = (),
                gender: str = "") -> List[str]:
    """生成 count 个互不重复、也不与已有 NPC 撞名的中文姓名。

    gender 给「女」/「男」就只从对应性别的名字池里取；空串＝两池混着取
    （老调用方式不受影响）。重名先判、再用不重复池兜底：抽干了也要出活，
    不能让建班挂掉。
    """
    taken = set(RESERVED_NAMES) | {str(x) for x in banned if x}
    want = normalize_gender(gender)
    if want in _GIVEN_BY_GENDER:
        one, two = _GIVEN_BY_GENDER[want]
    else:
        one, two = _GIVEN_F + _GIVEN_M, _GIVEN2_F + _GIVEN2_M
    out: List[str] = []
    guard = 0
    while len(out) < count and guard < count * 40:
        guard += 1
        surname = choice(r, _SURNAMES)
        given = choice(r, two) if chance(r, 0.55) else choice(r, one)
        name = surname + given
        if name in taken:
            continue
        taken.add(name)
        out.append(name)
    # 兜底：还没凑够就顺序补，宁可名字工整也不能少人
    for surname in _SURNAMES:
        if len(out) >= count:
            break
        for given in two + one:
            if len(out) >= count:
                break
            name = surname + given
            if name not in taken:
                taken.add(name)
                out.append(name)
    return out


# ================================================================ 三、小工具

def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return lo
    if v != v:  # NaN
        return lo
    return max(lo, min(hi, v))


def _seed_of(state: WorldState) -> int:
    return int(getattr(getattr(state, "meta", None), "seed", 0) or 0)


def _at(state: WorldState) -> str:
    """事件时间戳取仿真时刻而不是墙钟：两次重放才可能逐字节一致。

    和 sim/relations.py 同一个理由——它当初就是被 now_iso() 坑过。
    """
    stamp = str(getattr(getattr(state, "meta", None), "last_tick", "") or "")
    if stamp:
        try:
            return datetime.fromisoformat(stamp).replace(microsecond=0).isoformat()
        except ValueError:
            pass
    return datetime.now().replace(microsecond=0).isoformat()


def _to_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.strip()).date()
        except ValueError:
            return None
    return None


def _hard_mode(state: WorldState) -> bool:
    return str(getattr(getattr(state, "meta", None), "difficulty", "normal")) == DIFFICULTY_HARD


def _duty_weekdays(hard: bool) -> Tuple[int, ...]:
    return DUTY_WEEKDAYS_HARD if hard else DUTY_WEEKDAYS


def _slot_id(slot: Any) -> str:
    """slot 可能是 clock.Slot、dict 或裸字符串——合同只保证有 id。"""
    if isinstance(slot, str):
        return slot
    if isinstance(slot, dict):
        return str(slot.get("id") or "")
    return str(getattr(slot, "id", "") or "")


def _slot_kind(slot: Any) -> str:
    if isinstance(slot, dict):
        return str(slot.get("kind") or "")
    return str(getattr(slot, "kind", "") or "")


def _teacher(state: WorldState) -> str:
    """班主任姓名：关系网里有就用真名，没有就退成「班主任」。"""
    for npc in getattr(state, "npcs", None) or []:
        if str(getattr(npc, "role", "")) == "班主任":
            name = str(getattr(npc, "name", "") or "")
            if name:
                return name
    return "班主任"


def _self_name(state: WorldState) -> str:
    for cm in getattr(state, "klass", None) or []:
        if is_self(cm):
            return cm.name
    return SELF_LABEL


def _sorted_roster(state: WorldState) -> List[Classmate]:
    return sorted(list(getattr(state, "klass", None) or []), key=lambda c: int(c.seat_no or 0))


# ================================================================ 四、建班

def _assign_roles(r: random.Random, size: int, self_idx: int) -> Dict[int, Tuple[str, str]]:
    """把 14 个岗位发给「我」以外的同学。

    为什么把「我」先摘出去：班主任不会让同一个人既当班长又当主角的对照组；
    更实际的原因是主角的岗位应当由玩家自己的行为长出来，不是开局发的。
    """
    free = [i for i in range(size) if i != self_idx]
    r.shuffle(free)
    order: List[Tuple[str, str]] = [(ROLE_MONITOR, ""), (ROLE_STUDY, ""), (ROLE_LIFE, "")]
    order += [(ROLE_REP, s) for s in REP_SUBJECTS]
    order += [(ROLE_NET, ""), (ROLE_HUMOR, "")]
    return {idx: order[k] for k, idx in enumerate(free[: len(order)])}


#: 普通同学的一个人设（够具体，叙事层能直接用）。
#: {g} 是第三人称（她/他），由 _note_for 按这个人的性别填——主角是女生，
#: 同班同学里女生的比例也略高，人设句子不能一律写成「他」。
_NORMAL_NOTES: Tuple[str, ...] = (
    "坐在后门边上，谁进来都先看见{g}",
    "上课一直在桌洞里削铅笔，削完也不写字",
    "吃饭最快的一个，最后一节课就开始收拾餐卡",
    "篮球打得不错，作业永远抄别人的",
    "话不多，但{g}的卷子总在班里前几",
    "每节课下课都要去走廊上站一会儿",
    "跟你换过一次座位，后来没换回来",
    "下午第一节课永远在睡，老师也不叫了",
    "背书很快，背完就忘",
    "借出去的东西从不催人还，自己也从来不记得借给谁",
)


def _note_for(r: random.Random, role: str, subject: str, style: str,
              is_ace: bool, ability: float, gender: str = "") -> str:
    """一句人设。岗位特色必须写在这里，否则事件里只能靠职务名区分人。

    人称按 gender 填（{g}）：女生写「她」，男生写「他」，性别不明时退回名字都不用，
    直接写成不带人称的句子——宁可模糊，也不要写错人。
    """
    g = pronoun_of(gender, UNKNOWN_PRONOUN)
    if role == ROLE_MONITOR:
        raw = choice(r, (
            "老师不在的时候就是{g}说了算，记名字从不手软",
            "管纪律管得比班主任还细，谁讲话{g}都要看一眼",
            "成绩中上，嗓门大，班会全靠{g}撑",
        ))
    elif role == ROLE_STUDY:
        raw = choice(r, (
            "排名表是{g}贴的，也是{g}念的",
            "每次考完试第一时间把分数抄到本子上，比老师还快",
            "催作业的时候站在门口，谁也别想溜",
        ))
    elif role == ROLE_LIFE:
        raw = choice(r, (
            "班费记在一个小本子上，谁交没交{g}都记得",
            "管班费管得抠，买卷子纸都要比三家",
            "订水、买手套、收班费，全是{g}的事",
        ))
    elif role == ROLE_NET:
        if style == NET_SHOWOFF:
            raw = choice(r, (
                "老师一转背就切屏，投影仪已经因为{g}出过两回岔子",
                "讲台那台电脑是{g}的地盘，课上到一半能把桌面切回自己的",
                "会装机、会重装系统，也很会在课上显摆这两件事",
            ))
        else:
            raw = choice(r, (
                "讲台那台电脑的毛病{g}一个人能修好，不爱说话",
                "提前把课件拷到桌面，铃响就能用，谁也不知道是{g}弄的",
                "机房的机器哪台开不了机，{g}记得比老师清楚",
            ))
    elif role == ROLE_HUMOR:
        raw = choice(r, (
            "上课接梗第一名，被罚站的次数也是第一名",
            "成绩中下，但全班的气氛靠{g}撑着",
            "老师说一句{g}能接三句，全班笑完{g}自己站着",
        ))
    elif role == ROLE_REP:
        if is_ace:
            raw = choice(r, (
                "%s是{g}唯一认真听的课，别的课都在底下刷%s题" % (subject, subject),
                "%s考试常年九十几，收作业时一脸「这题不难吧」" % subject,
                "偏科偏得明明白白：%s年级前列，其它科目平平" % subject,
            ))
        else:
            raw = choice(r, (
                "自己%s都没整明白，收作业倒是催得最急" % subject,
                "%s课代表纯属被点名点上的，本门常年在及格线下" % subject,
                "偏科偏到了另一边：%s是{g}最不想看见的两个字" % subject,
            ))
    else:
        raw = choice(r, _NORMAL_NOTES)
    return raw.replace("{g}", g)


def _ability_for(r: random.Random, role: str, is_ace: bool) -> float:
    """学科水平。科代表必须两极——「一半很菜、一半偏科战神」是这一层的看点：
    职务和能力脱钩，才会出现「凭什么让这个人当科代表」这种真实的不服气。"""
    if role == ROLE_REP:
        return jitter(r, 0.85, 0.97) if is_ace else jitter(r, 0.15, 0.30)
    if role == ROLE_STUDY:
        return jitter(r, 0.72, 0.92)
    if role == ROLE_MONITOR:
        return jitter(r, 0.60, 0.85)
    if role == ROLE_LIFE:
        return jitter(r, 0.40, 0.68)
    if role == ROLE_NET:
        return jitter(r, 0.38, 0.70)
    if role == ROLE_HUMOR:
        # 成绩中下，但这类人是班里的关键人物（人缘那条由 closeness 与事件体现）
        return jitter(r, 0.25, 0.45)
    return jitter(r, 0.28, 0.78)


def _closeness_for(r: random.Random, role: str, gender: str = "") -> float:
    """跟「我」的亲近度。

    用户原话：这些人不需要跟我关系好，但他们的行为会实实在在影响我——
    所以基线刻意压低（普通同学 0.15~0.35）。

    性别分档再压一层：她是女生，跟男同学只能停在「普通同学」。
    女同学的区间照旧（0.12~0.50），男同学更低（0.04~0.18）且不超过
    CLASSMATE_CLOSENESS_CAP_MALE。两个区间刻意不重叠——否则「上限更低」只是
    一句空话，实测靠随机就能摸到同一个高度。
    """
    male = normalize_gender(gender) == GENDER_MALE
    if male:
        value = jitter(r, 0.04, min(0.18, CLASSMATE_CLOSENESS_CAP_MALE))
        return min(value, CLASSMATE_CLOSENESS_CAP_MALE)
    base = {
        ROLE_MONITOR: (0.22, 0.42), ROLE_STUDY: (0.18, 0.38), ROLE_LIFE: (0.20, 0.40),
        ROLE_NET: (0.18, 0.38), ROLE_HUMOR: (0.25, 0.50), ROLE_REP: (0.15, 0.35),
    }.get(role, (0.12, 0.36))
    return min(jitter(r, base[0], base[1]), CLASSMATE_CLOSENESS_CAP_FEMALE)


def _complete(members: Sequence[Classmate]) -> bool:
    """现有名单是不是一份合格的班：人数齐、学号是一套、岗位各就各位。"""
    if len(members) < CLASS_SIZE:
        return False
    seats = [int(m.seat_no or 0) for m in members]
    if sorted(seats) != list(range(1, CLASS_SIZE + 1)):
        return False                          # 学号必须恰好是 1..50 且不重复
    roles = [str(m.role or "") for m in members]
    if roles.count(ROLE_MONITOR) != 1 or roles.count(ROLE_STUDY) != 1:
        return False
    if roles.count(ROLE_LIFE) != 1 or roles.count(ROLE_NET) != 1:
        return False
    if roles.count(ROLE_HUMOR) != 1:
        return False
    reps = [m for m in members if str(m.role or "") == ROLE_REP]
    if len(reps) != len(REP_SUBJECTS):
        return False
    return {str(m.subject or "") for m in reps} == set(REP_SUBJECTS)


def ensure_class(state: WorldState, seed: Optional[int] = None) -> None:
    """幂等建班：50 人、学号 1..50 洗牌分配、14 个岗位就位。

    幂等靠 _complete() 判：合格的名单一个字节都不动（学号尤其不能动）；
    不合格（老存档 klass 为空、或只有半份残缺名单）就整份重建——
    重建走的是同一套 (seed, 盐) 随机流，所以重建结果与首次建班完全一致。
    """
    members = list(getattr(state, "klass", None) or [])
    if _complete(members):
        return

    size = CLASS_SIZE
    seed_value = int(seed if seed is not None else _seed_of(state))
    r_seat = rng_for(seed_value, "klass", "seats")
    r_name = rng_for(seed_value, "klass", "names")
    r_role = rng_for(seed_value, "klass", "roles")
    r_trait = rng_for(seed_value, "klass", "traits")

    seats = list(range(1, size + 1))
    r_seat.shuffle(seats)                    # 学号先洗牌：不是按创建顺序发的

    self_idx = r_trait.randrange(size)       # 我在哪个位置也是随机的
    plan = _assign_roles(r_role, size, self_idx)

    rep_idx = [i for i, spec in plan.items() if spec[0] == ROLE_REP]
    r_trait.shuffle(rep_idx)                 # 谁偏科、谁很菜，随机分
    n_ace = 5 if chance(r_trait, 0.5) else 4  # 九个科代表里都是「一半左右」偏科战神
    ace_set = set(sample_k(r_trait, rep_idx, n_ace))

    self_name = str(getattr(getattr(state, "self_state", None), "nickname", "") or "麦麦")

    # ---- 性别：26 女 24 男，我先占一个女生位。
    # 洗牌用独立随机流（"klass"/"gender"），这样别处的抽样不会因为这次改动漂移。
    r_gender = rng_for(seed_value, "klass", "gender")
    genders: List[str] = [GENDER_FEMALE] * FEMALE_COUNT + [GENDER_MALE] * MALE_COUNT
    r_gender.shuffle(genders)
    if genders[self_idx] != SELF_GENDER and SELF_GENDER in genders:
        # 主角固定是女生：抽到男生位就跟第一个女生位对调（确定性，不看墙钟）
        swap = genders.index(SELF_GENDER)
        genders[self_idx], genders[swap] = genders[swap], genders[self_idx]
    genders[self_idx] = SELF_GENDER

    female_slots = [i for i in range(size) if i != self_idx and genders[i] == GENDER_FEMALE]
    male_slots = [i for i in range(size) if i != self_idx and genders[i] == GENDER_MALE]
    female_names = _make_names(r_name, len(female_slots), banned=[self_name],
                               gender=GENDER_FEMALE)
    male_names = _make_names(r_name, len(male_slots),
                             banned=[self_name] + female_names, gender=GENDER_MALE)

    people: List[Classmate] = []
    for idx in range(size):
        role, subject = plan.get(idx, (ROLE_NORMAL, ""))
        is_ace = idx in ace_set
        gender = SELF_GENDER if idx == self_idx else genders[idx]
        if idx == self_idx:
            name, note, style = self_name, SELF_NOTE, ""
            ability = jitter(r_trait, 0.35, 0.62)
        else:
            if gender == GENDER_FEMALE:
                name = female_names.pop(0) if female_names else "同学"
            else:
                name = male_names.pop(0) if male_names else "同学"
            style = ""
            if role == ROLE_NET:
                # 人格建班时定死（存进存档），不然同一个人今天安静明天显摆
                style = NET_SHOWOFF if chance(r_trait, 0.5) else NET_QUIET
            elif role == ROLE_HUMOR:
                style = HUMOR_STYLE
            ability = _ability_for(r_trait, role, is_ace)
            note = _note_for(r_trait, role, subject, style, is_ace, ability, gender)
        people.append(Classmate(
            seat_no=int(seats[idx]),
            name=name,
            role=role,
            gender=gender,
            subject=subject,
            ability=round(_clamp(ability), 3),
            style=style,
            closeness=round(_closeness_for(r_trait, role, gender), 3),
            note=note,
        ))

    state.klass = sorted(people, key=lambda c: int(c.seat_no))


# ================================================================ 五、查询

def roster(state: WorldState) -> List[Classmate]:
    """全班名单，按学号排。klass 为空（老存档）时自动补建。"""
    ensure_class(state)
    return _sorted_roster(state)


def by_role(state: WorldState, role: str) -> List[Classmate]:
    """按职务过滤。科代表传 ROLE_REP 拿回 9 个人（顺序按 REP_SUBJECTS）。"""
    ensure_class(state)
    want = str(role or "")
    hits = [c for c in _sorted_roster(state) if str(c.role or "") == want]
    if want == ROLE_REP:
        order = {s: i for i, s in enumerate(REP_SUBJECTS)}
        hits.sort(key=lambda c: order.get(str(c.subject or ""), len(order)))
    return hits


def rep_of(state: WorldState, subject: str) -> Optional[Classmate]:
    """某一科的科代表；副科（体育/信息…）没有科代表，返回 None。"""
    for cm in by_role(state, ROLE_REP):
        if str(cm.subject or "") == str(subject or ""):
            return cm
    return None


def net_admin(state: WorldState) -> Optional[Classmate]:
    hits = by_role(state, ROLE_NET)
    return hits[0] if hits else None


def humor_leader(state: WorldState) -> Optional[Classmate]:
    hits = by_role(state, ROLE_HUMOR)
    return hits[0] if hits else None


def _by_seat(state: WorldState) -> Dict[int, Classmate]:
    return {int(c.seat_no): c for c in _sorted_roster(state)}


# ================================================================ 六、值日轮值

def is_big_cleaning(d: Any) -> bool:
    """周五＝大扫除（全员）。这一节在课表里就是「大扫除」，不是额外加的一节。"""
    day = _to_date(d)
    return bool(day) and day.weekday() == BIG_CLEANING_WEEKDAY


def _duty_ordinal(d: date, hard: bool) -> int:
    """从锚点算起，第 d 天**之前**已经过了几个值班日。

    纯日期函数：不存游标、不看存档，所以离线几天再回来也不会错位；
    负数日子（锚点之前）用 divmod 的欧几里得语义也能算对。
    """
    total = (d - DUTY_EPOCH).days
    weeks, rem = divmod(total, 7)
    per_week = len(_duty_weekdays(hard))
    return weeks * per_week + sum(1 for wd in _duty_weekdays(hard) if wd < rem)


def duty_today(state: WorldState, d: Any) -> List[Classmate]:
    """当天值日生：按学号顺序轮，每天 2 人；周五不排（大扫除全员）。

    轮法是「连续学号 + 每天前进两位」：指针一天走两个人，所以
    50 人正好 25 个值班日转一圈，跨周不断档，15 天内不会重复同一个人。
    """
    ensure_class(state)
    day = _to_date(d)
    if day is None:
        return []
    hard = _hard_mode(state)
    if day.weekday() not in _duty_weekdays(hard):
        return []
    seats = _by_seat(state)
    ordered = [seats[k] for k in sorted(seats)]
    if not ordered:
        return []
    start = (_duty_ordinal(day, hard) * DUTY_PER_DAY) % len(ordered)
    out: List[Classmate] = []
    for k in range(min(DUTY_PER_DAY, len(ordered))):
        out.append(ordered[(start + k) % len(ordered)])
    return out


def duty_week(state: WorldState, start: Any) -> List[Dict[str, Any]]:
    """从 start 起连续 7 天的值日表（WebUI 与测试都用它看轮值是否连续）。"""
    first = _to_date(start)
    if first is None:
        return []
    out: List[Dict[str, Any]] = []
    for k in range(7):
        day = first + timedelta(days=k)
        crew = duty_today(state, day)
        out.append({
            "date": day.isoformat(),
            "weekday": day.weekday(),
            "big_cleaning": is_big_cleaning(day),
            "seats": [int(c.seat_no) for c in crew],
            "names": [c.name for c in crew],
        })
    return out


# ================================================================ 七、岗位事件原型

#: 每条原型＝一种「某岗位的人做了某事」。字段说明：
#:   role      哪个岗位做（找不到这个人就不生成）
#:   scenes    发生在哪类时段（class/break/study/meal/rest/free）
#:   base      基础权重（乘上调制项后再抽）
#:   mul       线性调制 ((上下文量, 斜率, 截距), …)
#:   texts     完整句子池，{n}=人名，{s}=科目
#:   valence   情绪方向区间
#:   effect    落在 meta 上的数值效果（引擎统一应用）
#:   tags      给回忆库与近用避让用的标签
#:   weight    事件权重（≥1.2 或者情绪重才进回忆）
#:   anomaly   core/beats.py 的异常类型，便于叙事层复用同一套 cue
#:   need_style / need_ace  岗位人格或水平门槛
_PROTOS: Tuple[Dict[str, Any], ...] = (
    # ---------------------------------------------------------- 网管
    {
        "key": "net_showoff_crash", "role": ROLE_NET, "scenes": ("class",),
        "base": 2.6, "need_style": NET_SHOWOFF,
        "mul": (("focus", -0.45, 1.25), ("fatigue", 0.35, 0.75)),
        "texts": (
            "{n}在讲台上把屏幕切回桌面，投影仪啪一下黑了，全班等了两分钟",
            "老师转身写板书，{n}手快切了个界面出来，后排一句「卧槽」把全班暴露了",
            "{n}非要给老师演示{g}新装的软件，结果驱动没装好，这节课的课件打不开了",
        ),
        "valence": (-0.45, -0.10),
        "effect": {"mood": -0.03, "focus": -0.06, "stress": 0.02},
        "tags": ("班级", "网管", "设备"),
        "weight": 1.3, "anomaly": "equipment_fail",
    },
    {
        "key": "net_showoff_show", "role": ROLE_NET, "scenes": ("break", "free"),
        "base": 0.9, "need_style": NET_SHOWOFF,
        "mul": (("mood", 0.5, 0.6),),
        "texts": (
            "{n}蹲在讲台底下拆机箱，说风扇该清了，围了一圈人看",
            "课间{n}把老师电脑的桌面壁纸换成了表情包，说「反正老师不看」",
            "{n}在讲台上演示{g}自己写的自动关机脚本，五分钟后全班电脑一起关了",
        ),
        "valence": (-0.10, 0.35),
        "effect": {"mood": 0.02, "focus": -0.02},
        "tags": ("班级", "网管", "课间"),
        "weight": 1.1, "anomaly": "none",
    },
    {
        "key": "net_quiet_fix", "role": ROLE_NET, "scenes": ("class", "break"),
        "base": 0.75, "need_style": NET_QUIET,
        "mul": (("fatigue", 0.4, 0.7),),
        "texts": (
            "投影仪是{n}提前插好的，这节课一次没闪",
            "{n}一声不响把课件拷到了桌面，铃响就能点开，老师还以为是自己弄的",
            "机房的机器开不了机，{n}过去按了两下就好了，谁也没注意到是{g}",
        ),
        "valence": (0.02, 0.25),
        "effect": {"focus": 0.03, "mood": 0.01},
        "tags": ("班级", "网管", "帮忙"),
        "weight": 0.9, "anomaly": "none",
    },
    # ---------------------------------------------------------- 搞笑担当
    {
        "key": "humor_class", "role": ROLE_HUMOR, "scenes": ("class",),
        "base": 1.55,
        "mul": (("mood", -1.0, 1.6), ("fatigue", 0.25, 0.8)),
        "texts": (
            "{n}接了老师一句梗，全班笑趴了，老师转过身把{g}叫起来站到下课",
            "{n}学数学老师念课件的口气念了一句，连前排都笑出了声，紧接着被点名",
            "老师问「听懂没有」，{n}大声说「听懂了但不会」，全班笑，{g}被罚站",
            "{n}在被点名回答时故意念错，全班哄笑，老师把书往讲台上一拍",
            "{n}把课本卷成话筒，压低嗓子学班主任：「我再讲两分钟。」后排小声接：「上节课您也这么说。」",
            "老师问还有没有问题，{n}举手问下课能不能提前三分钟，老师没笑，后排先憋不住了",
            "{n}说黑板上的圆周率背得比{g}家WiFi密码还熟，老师让{g}起来把刚讲的题再说一遍，后排先笑出了声",
            "投影切到下一页，{n}看着配图小声说：「这不就是班主任从后门看我们的视角。」前排笑得肩膀直抖",
            "{n}举手说想上厕所，老师问刚才那题选什么，{g}答得比谁都快：「厕所。」有人笑得直拍桌",
        ),
        "valence": (-0.35, 0.30),
        "effect": {"mood": 0.05, "focus": -0.05, "stress": 0.01},
        "tags": ("班级", "搞笑担当", "课堂"),
        "weight": 1.35, "anomaly": "humor_break",
    },
    {
        "key": "humor_break", "role": ROLE_HUMOR, "scenes": ("break", "free", "meal"),
        "base": 0.95,
        "mul": (("mood", -0.8, 1.5),),
        "texts": (
            "{n}在走廊上现学现卖，一群人围着笑，铃响才散",
            "{n}讲了个昨天晚上的事，饭桌上笑得有人被呛到",
            "{n}把班主任的口头禅编成了一段，走廊里有人刚学半句，本尊正好从前门进来，全体一秒散开",
            "{n}端着餐盘在食堂转了一圈回来说：「今天的番茄炒蛋认识我，没敢多放番茄。」同桌笑得饭粒喷回了餐盘。",
            "课间{n}折了架纸飞机，瞄准垃圾桶，结果一头扎进班长刚收齐的作业本里，拔出来时机头还沾着红笔印，围着的人笑得直拍栏杆。",
            "{n}在走廊学隔壁班主任背手走路，转过拐角看见本尊，立刻改口说是来找厕所的，旁边两个人笑得蹲在地上。",
            "{n}夸口能单手拧开同桌的保温杯，憋得脸都红了，杯子递给旁边的人，人家一拧就开，一圈人笑得前仰后合。",
            "{n}说昨晚梦见自己考了满分，大家伸长脖子等下文，{g}补了一句：「卷子发下来，是别人的。」一桌人哄笑，他把最后一块排骨夹走了。",
            "{n}把辣条藏在袖口带进教室，撕包装的声音响得像拆房，全班停了两秒，老师问：「什么声音？」{g}答：「可能是装修。」后排憋笑憋得肩膀直抖。",
        ),
        "valence": (0.10, 0.45),
        "effect": {"mood": 0.05, "stress": -0.02},
        "tags": ("班级", "搞笑担当", "课间"),
        "weight": 1.15, "anomaly": "none",
    },
    # ---------------------------------------------------------- 班长
    {
        "key": "monitor_quiet_down", "role": ROLE_MONITOR, "scenes": ("class", "study"),
        "base": 0.95,
        "mul": (("stress", 0.7, 0.75), ("focus", -0.5, 1.2)),
        "texts": (
            "{n}在后排敲了敲桌子说「别说了」，教室真的安静下来",
            "{n}站起来喊了一声「老师还没来呢，都坐好」，声音比广播还响",
            "{n}把说话的人名字记在纪律本上，其中一个是我",
        ),
        "valence": (-0.25, 0.10),
        "effect": {"focus": 0.04, "mood": -0.01, "stress": 0.01},
        "tags": ("班级", "班长", "纪律"),
        "weight": 1.15, "anomaly": "teacher_talk",
    },
    {
        "key": "monitor_chores", "role": ROLE_MONITOR, "scenes": ("break", "free"),
        "base": 0.8,
        "texts": (
            "{n}在门口拦住要去打球的人：「先把桌椅摆齐再走」",
            "{n}拿着名单在教室里转，检查谁的值日还没做完",
            "{n}把隔壁班扔过来的纸团捡起来，顺手在门口写了一张「禁止乱扔」",
        ),
        "valence": (-0.10, 0.25),
        "effect": {"mood": -0.005, "stress": 0.005},
        "tags": ("班级", "班长", "杂务"),
        "weight": 0.95, "anomaly": "none",
    },
    # ---------------------------------------------------------- 学习委员
    {
        "key": "study_grade_list", "role": ROLE_STUDY, "scenes": ("class", "break"),
        "base": 0.85,
        "mul": (("stress", 0.5, 0.8),),
        "texts": (
            "{n}把上周的排名表贴在后面黑板上，围着看的人比平时都多",
            "{n}站在讲台上念分数，念到我的时候声音停了一下",
            "{n}把错题统计表发下来，说「这题全班一半人错了」",
        ),
        "valence": (-0.45, -0.05),
        "effect": {"stress": 0.05, "mood": -0.03},
        "tags": ("班级", "学习委员", "考试"),
        "weight": 1.3, "anomaly": "quiz",
    },
    {
        "key": "study_push", "role": ROLE_STUDY, "scenes": ("break", "study", "class"),
        "base": 1.15,
        "texts": (
            "{n}抱着作业本从我旁边过去，说「就剩你一个人了」",
            "{n}在黑板上写「今天放学前交数学作业」，后面还画了个感叹号",
            "{n}催作业催到第三遍，说「再不交我就报给老师了」",
            "{n}把作业本摞得比人还高，抱着往办公室走，路上掉了一本",
        ),
        "valence": (-0.35, 0.05),
        "effect": {"stress": 0.04, "focus": 0.02},
        "tags": ("班级", "学习委员", "作业"),
        "weight": 1.1, "anomaly": "none",
    },
    # ---------------------------------------------------------- 生活委员
    {
        "key": "life_fee", "role": ROLE_LIFE, "scenes": ("break", "class", "meal"),
        "base": 0.9,
        "texts": (
            "{n}拿着小本子挨个收班费，说我上次交的十块还没记上",
            "{n}在班里传一个本子签字，说这学期的卷子纸钱要交二十",
            "{n}说班费只剩三十七块了，问谁还欠着，教室里没人吭声",
        ),
        "valence": (-0.35, -0.05),
        "effect": {"stress": 0.02, "mood": -0.02, "money": -10.0},
        "tags": ("班级", "生活委员", "班费"),
        "weight": 1.1, "anomaly": "none",
    },
    {
        "key": "life_supply", "role": ROLE_LIFE, "scenes": ("break", "free", "class"),
        "base": 0.7,
        "texts": (
            "{n}把班费买的手套、洗衣粉搬到教室后面，说大扫除要用",
            "{n}拖着一箱矿泉水进来，一人一瓶，说这次是班费出的",
            "{n}在讲台边发垃圾袋，说「谁桌下有纸自己捡一下」",
        ),
        "valence": (0.05, 0.35),
        "effect": {"mood": 0.03, "fatigue": -0.01},
        "tags": ("班级", "生活委员", "杂务"),
        "weight": 1.0, "anomaly": "none",
    },
    # ---------------------------------------------------------- 科代表（战神）
    {
        "key": "rep_ace_flex", "role": ROLE_REP, "scenes": ("class", "break"),
        "base": 0.9, "need_ace": True, "need_subject": True,
        "texts": (
            "{n}自己{s}考了九十几，站在讲台上说「这题不难吧」，全班想打人",
            "{n}把{s}卷子发下来，一边发一边说「这题我三分钟就做完了」",
            "老师在{s}课上夸{n}，说「你们要是有{g}一半」，教室里一片叹气",
        ),
        "valence": (-0.55, -0.10),
        "effect": {"stress": 0.05, "mood": -0.04, "emotion": -0.02},
        "tags": ("班级", "科代表", "偏科"),
        "weight": 1.35, "anomaly": "teacher_talk",
    },
    {
        "key": "rep_ace_help", "role": ROLE_REP, "scenes": ("break", "study", "class"),
        "base": 0.6, "need_ace": True, "need_subject": True,
        "texts": (
            "{n}把{s}笔记推过来，说「你先抄，抄完我再讲一遍」",
            "{n}在黑板上留了一道{s}题，说谁做出来{g}请喝奶茶",
            "问{n}一道{s}题，{g}没抬头就报出了答案，还顺口讲了思路",
        ),
        "valence": (0.05, 0.40),
        "effect": {"mood": 0.04, "focus": 0.03, "ability": 0.004},
        "tags": ("班级", "科代表", "帮忙"),
        "weight": 1.0, "anomaly": "none",
    },
    # ---------------------------------------------------------- 科代表（很菜）
    {
        "key": "rep_weak_chase", "role": ROLE_REP, "scenes": ("class", "break", "study"),
        "base": 1.15, "need_ace": False, "need_subject": True,
        "texts": (
            "{n}自己{s}也没学明白，收作业倒是全校最勤，追到厕所门口",
            "{n}把{s}作业本抱来，一本一本地数，说少了两本问我是不是我的",
            "{n}在{s}课上被老师问住了，站在那儿翻书翻了半天",
            "{n}替{s}老师催卷子，说「今天必须交」，可{g}自己那张也空着",
        ),
        "valence": (-0.30, 0.15),
        "effect": {"stress": 0.03, "mood": 0.01},
        "tags": ("班级", "科代表", "作业"),
        "weight": 1.15, "anomaly": "none",
    },
    {
        "key": "rep_weak_scolded", "role": ROLE_REP, "scenes": ("class",),
        "base": 0.85, "need_ace": False, "need_subject": True,
        "texts": (
            "老师把{s}作业往讲台上一摔：「科代表呢？作业都收不齐？」{n}低着头站起来",
            "{n}被叫到讲台前，老师让{g}把没交{s}作业的名字念一遍，{g}念错了一个",
            "{n}交{s}作业的时候少了一摞，老师说「你怎么连这个都数不清」",
        ),
        "valence": (-0.50, -0.15),
        "effect": {"stress": 0.04, "mood": -0.03},
        "tags": ("班级", "科代表", "挨批"),
        "weight": 1.3, "anomaly": "teacher_talk",
    },
)

#: 场景 -> 事件概率基线。课堂不空、课间最多（课间是班里最热闹的时候）。
#: 定这个档位是算过的：一个教学日约 20 个时段，乘下来约 3 条班级事件——
#: 再多就会把 core/events.py 的「我的处境」挤成配角，一天刷十几条谁也记不住。
_SCENE_P: Dict[str, float] = {
    "class": 0.15, "study": 0.10, "break": 0.22, "meal": 0.08,
    "rest": 0.04, "free": 0.10, "wake": 0.04, "sleep": 0.0,
}

#: 课堂里最常见的是「这一节谁的课」——本科科代表出现概率更高
_SUBJECT_BOOST = 1.9
#: 信息课网管更活跃（机房就是网管的地盘），体育课电脑根本不在场
_NET_BY_SUBJECT = {"信息": 1.8, "体育": 0.0, "音乐": 0.2, "美术": 0.3}


def _scene_of(slot: Any) -> str:
    kind = _slot_kind(slot)
    if kind in _SCENE_P:
        return kind
    sid = _slot_id(slot)
    return "break" if sid.startswith("break") else ("class" if sid.startswith("period") else "free")


def _cm_for_proto(state: WorldState, proto: Dict[str, Any], scene: str,
                  subject: str) -> Optional[Classmate]:
    """给原型找一个合适的执行者；找不到（这个班没有该岗位）就不生成。"""
    role = str(proto["role"])
    if role == ROLE_REP:
        if not subject or subject not in REP_SUBJECTS:
            return None                      # 副科没有科代表，硬塞就串味了
        cm = rep_of(state, subject)
    elif role == ROLE_NET:
        cm = net_admin(state)
    elif role == ROLE_HUMOR:
        cm = humor_leader(state)
    else:
        hits = by_role(state, role)
        cm = hits[0] if hits else None
    if cm is None:
        return None
    style = str(proto.get("need_style") or "")
    if style and str(cm.style or "") != style:
        return None                          # 人格不对：安静的网管不会显摆
    if "need_ace" in proto:
        ace = float(cm.ability) >= 0.70
        if ace != bool(proto["need_ace"]):
            return None
    return cm


def _weight_of(proto: Dict[str, Any], state: WorldState, scene: str,
               subject: str, cm: Classmate) -> float:
    """原型权重 = base × 各调制项 × 岗位/场景贴合度。"""
    needs = getattr(state, "needs", None)

    def ctx(name: str) -> float:
        if name == "subject_match":
            return 1.0 if (subject and str(cm.subject or "") == subject) else 0.0
        return _clamp(float(getattr(needs, name, 0.5)) if needs is not None else 0.5)

    w = float(proto.get("base", 1.0))
    for name, slope, intercept in proto.get("mul", ()):  # 数据驱动，不做 if 堆
        w *= max(0.05, float(intercept) + float(slope) * ctx(name))

    if str(proto["role"]) == ROLE_REP and subject and str(cm.subject or "") == subject:
        w *= _SUBJECT_BOOST                   # 上数学课，数学科代表更容易出现
    if str(proto["role"]) == ROLE_NET and subject in _NET_BY_SUBJECT:
        w *= _NET_BY_SUBJECT[subject]
    if scene == "class" and str(proto["role"]) == ROLE_HUMOR:
        w *= 1.0 + 0.6 * (1.0 - _clamp(float(getattr(needs, "mood", 0.5))))  # 气氛差时更爱来事
    return max(0.0, w)


def _recent_texts(state: WorldState, window: int = 10) -> set:
    """近用避让：最近说过的话不再原样复读（依赖 state.recent，可落盘可重放）。"""
    rows = list(getattr(state, "recent", None) or [])[-window:]
    return {str(r.get("text") or "") for r in rows if isinstance(r, dict)}


def _render(r: random.Random, proto: Dict[str, Any], cm: Classmate,
            subject: str, used: set, recent_order: Sequence[str] = ()) -> str:
    texts = [t for t in proto.get("texts", ()) if t]
    if not texts:
        return ""
    rendered = [_fill(t, cm, subject) for t in texts]
    fresh = [text for text in rendered if text not in used]
    if fresh:
        return choice(r, fresh)
    # 同一个岗位的话都用过一轮了，就从最久没说的那句重新轮，不盯着一句复读。
    history = list(recent_order)
    def last_gap(text: str) -> int:
        for back, old in enumerate(reversed(history), 1):
            if old == text:
                return back
        return len(history) + 1
    longest = max(last_gap(text) for text in rendered)
    oldest = [text for text in rendered if last_gap(text) == longest]
    return choice(r, oldest)


def _fill(template: str, cm: Classmate, subject: str) -> str:
    """填 {n}=人名、{s}=科目、{g}=第三人称（她/他）。脏模板不许把抽样打断，原样返回就行。"""
    try:
        return template.format(n=cm.name, s=subject or "这一科",
                               g=pronoun_of(getattr(cm, "gender", ""), UNKNOWN_PRONOUN))
    except (KeyError, IndexError, ValueError):
        return template


def _mk_event(state: WorldState, *, scene: str, cm: Classmate, text: str,
              valence: float, effect: Dict[str, float], tags: Sequence[str],
              meta: Dict[str, Any], weight: float, kind: str,
              post: Optional[str] = None) -> LifeEvent:
    """组一条 LifeEvent。

    「我」在不在场里很要紧：文本里出现「我」（被记名字、被催作业）才全额扣
    我的数值；只是别人闹的一出，效果打对折——不然班里随便谁闹一下，我都跟着掉情绪。
    """
    involves_self = "我" in text
    actors = [cm.name]
    if involves_self:
        actors.append(_self_name(state))
    scale = 1.0 if involves_self else 0.5
    body = {k: round(float(v) * scale, 4) for k, v in effect.items()}
    meta_full: Dict[str, Any] = {
        "klass": str(meta.get("klass") or ""),
        "role": str(post or cm.role or ""),
        "seat": int(cm.seat_no),
        "actor": cm.name,
        "scene": scene,
        "anomaly": str(meta.get("anomaly") or "none"),
        "self_involved": involves_self,
    }
    if cm.subject:
        meta_full["rep_subject"] = str(cm.subject)
    # 调用方给的额外线索（分工 tasks / 值日座位 seats / 班会议题 topic / 班主任姓名…）
    # 一律原样带上：叙事层与 WebUI 要用，而引擎只认 needs 那几个键，多出来不会误伤。
    for key, value in meta.items():
        if key in ("klass", "anomaly", "slot", "scene"):
            continue
        meta_full.setdefault(key, value)
    meta_full.update(body)
    return LifeEvent(
        at=_at(state),
        slot=str(meta.get("slot") or scene),
        kind=kind,
        subject=(str(cm.subject) if cm.subject else None),
        actors=actors,
        valence=round(_clamp(valence, -1.0, 1.0), 3),
        text=text,
        tags=["klass", str(post or cm.role)] + [str(t) for t in tags],
        meta=meta_full,
        weight=float(weight),
    )


def maybe_event(state: WorldState, slot: Any, subject: Optional[str],
                r: random.Random) -> List[LifeEvent]:
    """课堂/课间抽样：某个岗位的人做了一件有岗位特色的事，落在我头上。

    返回 0 或 1 条。这是「别人的行为实实在在影响我上课下课」的落点：
    班长的纪律本、科代表的催缴、网管的设备、搞笑担当的哄笑，都会改我的
    focus/stress/mood（写在 meta 里，引擎统一应用）。
    """
    ensure_class(state)
    scene = _scene_of(slot)
    p = _SCENE_P.get(scene, 0.0)
    if p <= 0 or not chance(r, p):
        return []
    subj = str(subject or "")
    used = _recent_texts(state)
    evo = getattr(state, "evolution", None)
    said: List[str] = []
    if isinstance(evo, dict):
        saved = evo.get("_klass_line_history")
        if isinstance(saved, list):
            said = [str(item) for item in saved if isinstance(item, str)][-48:]
    used.update(said)

    pairs: List[Tuple[Dict[str, Any], float]] = []
    holders: Dict[str, Classmate] = {}
    for proto in _PROTOS:
        if scene not in proto.get("scenes", ()):
            continue
        cm = _cm_for_proto(state, proto, scene, subj)
        if cm is None:
            continue
        w = _weight_of(proto, state, scene, subj, cm)
        if w <= 0:
            continue
        pairs.append((proto, w))
        holders[str(proto["key"])] = cm
    if not pairs:
        return []

    proto = weighted(r, pairs)
    cm = holders[str(proto["key"])]
    text = _render(r, proto, cm, subj, used, said)
    if not text:
        return []
    if isinstance(evo, dict):
        evo["_klass_line_history"] = (said + [text])[-60:]
    valence = jitter(r, float(proto["valence"][0]), float(proto["valence"][1]))
    valence += (float(getattr(state.needs, "mood", 0.55)) - 0.5) * 0.15
    kind = "课堂" if scene in ("class", "study") else "人际"
    return [_mk_event(
        state, scene=scene, cm=cm, text=text, valence=valence,
        effect=dict(proto.get("effect") or {}),
        tags=tuple(proto.get("tags") or ()),
        meta={"klass": proto["key"], "anomaly": proto.get("anomaly"), "slot": _slot_id(slot) or scene},
        weight=float(proto.get("weight", 1.0)),
        kind=kind,
    )]


# ================================================================ 八、扫除

#: 大扫除分工。具体到「谁干什么」，不是一句「全班大扫除了」。
_CLEAN_TASKS: Tuple[str, ...] = (
    "擦窗", "扫地", "拖地", "倒垃圾", "擦黑板", "摆桌椅", "擦讲台", "倒水桶",
)

_DAILY_CLEAN_TASKS: Tuple[str, ...] = ("扫地", "拖地", "倒垃圾", "擦黑板")


#: 值日打扫落在哪个时段（core/clock.py 的 cleaning_daily：21:40-21:55）
DUTY_SLOT_ID = "cleaning_daily"


def cleaning_event(state: WorldState, d: Any, r: random.Random,
                   slot: Any = None) -> List[LifeEvent]:
    """扫除事件。

    - 周五第七节是**大扫除**：全班 50 个人都参加，所以这里出的是「分工」——
      谁擦窗、谁拖地、谁倒垃圾，具体到人；
    - 其余上学日晚上是**值日**：按学号轮到的两个人，出的是「今天轮到谁」。
    两条路径共用同一个入口，引擎不用分叉判断。

    slot 是可选的第四位参数（合同签名是三位，这里只做加法，不影响老调用）：
    不传＝按日期判断，行为与合同一致；传了＝只在**该出这件事的那个时段**出，
    其余时段返回空。为什么需要它：周五既有第七节（大扫除）又有 21:40 的
    cleaning_daily，两个时段都会问「今天谁扫除」，只认日期就会把大扫除说两遍。
    """
    ensure_class(state)
    day = _to_date(d)
    if day is None:
        return []

    if slot is not None:
        sid = _slot_id(slot)
        if is_big_cleaning(day):
            if sid != "period_7":      # 周五只认第七节，晚上不再排值日
                return []
        elif sid != DUTY_SLOT_ID:      # 普通日只认晚自习后的值日时段
            return []

    if is_big_cleaning(day):
        return _big_cleaning_event(state, day, r)
    return _daily_cleaning_event(state, day, r)


def _big_cleaning_event(state: WorldState, day: date, r: random.Random) -> List[LifeEvent]:
    people = roster(state)
    if not people:
        return []
    tasks = list(sample_k(r, _CLEAN_TASKS, 5))
    # 大扫除是「所有人都要参加」，所以我不靠抽样——固定占一个活。
    # 抽不到我，事件就变成「他们干了什么」，跟用户要的「我被分到擦窗」是两回事。
    others = [c for c in people if not is_self(c)]
    crew = sample_k(r, others, max(0, len(tasks) - 1))

    parts: List[str] = []
    for task, cm in zip(tasks, crew):
        parts.append("%s%s" % (cm.name, task))
    parts.append("我被分到%s" % tasks[-1])      # 换成第一人称，这件事才贴在我身上
    life_cm = (by_role(state, ROLE_LIFE) or [None])[0]
    text = "周五第七节大扫除，全班五十个人都动起来：%s" % "，".join(parts)
    if life_cm is not None and not is_self(life_cm):
        text += "；%s在后门发手套和洗衣粉" % life_cm.name
    text += "。"
    events = [_mk_event(
        state, scene="cleaning", cm=(crew[0] if crew else people[0]),
        text=text, valence=jitter(r, -0.20, 0.10),
        effect={"fatigue": 0.06, "mood": -0.01, "stress": -0.01},
        tags=("班级", "大扫除", "全员"),
        meta={"klass": "big_cleaning", "anomaly": "none",
              "slot": "cleaning", "tasks": list(tasks), "all_in": True},
        weight=1.35, kind="生活", post="大扫除",
    )]
    events.append(_mk_event(
        state, scene="cleaning", cm=(life_cm or people[0]),
        text=choice(r, (
            "大扫除点名的时候班主任站在门口数人，一个都没少",
            "大扫除扫到一半，班长拿着名单挨个核对，说「擦窗的再擦一遍」",
            "大扫除最后十分钟，垃圾袋堆在门口，比人还高",
        )),
        valence=jitter(r, -0.10, 0.25),
        effect={"fatigue": 0.03, "mood": 0.01},
        tags=("班级", "大扫除"),
        meta={"klass": "big_cleaning_check", "anomaly": "none", "slot": "cleaning"},
        weight=1.05, kind="生活", post="大扫除",
    ))
    return events


def _daily_cleaning_event(state: WorldState, day: date, r: random.Random) -> List[LifeEvent]:
    crew = duty_today(state, day)
    if not crew:
        return []                              # 周五不排值日：大扫除全员
    tasks = sample_k(r, _DAILY_CLEAN_TASKS, min(len(crew), len(_DAILY_CLEAN_TASKS)))
    parts: List[str] = []
    mine = False
    for task, cm in zip(tasks, crew):
        if is_self(cm):
            mine = True
            parts.append("我%s" % task)
        else:
            parts.append("%s%s" % (cm.name, task))
    text = "晚自习后值日：%s。" % "，".join(parts)
    if mine:
        text = "今天值日轮到我，%s。" % "，".join(parts)
    return [_mk_event(
        state, scene="cleaning", cm=crew[0],
        text=text, valence=jitter(r, -0.35, -0.05) if mine else jitter(r, -0.15, 0.10),
        effect={"fatigue": 0.05, "mood": -0.02} if mine else {"fatigue": 0.01},
        tags=("班级", "值日"),
        meta={"klass": "daily_cleaning", "anomaly": "none", "slot": "cleaning_daily",
              "seats": [int(c.seat_no) for c in crew]},
        weight=1.25 if mine else 0.95, kind="生活", post="值日",
    )]


# ================================================================ 九、班会

#: 班会讨论的「本周班级问题」。前半句是问题，后半句是班会上的处理办法。
_MEETING_TOPICS: Tuple[Tuple[str, str], ...] = (
    ("迟到", "这周迟到的人比上周多，班主任让班长把名字念了一遍"),
    ("作业", "作业缺交的人数报了三个，班主任说下周开始一个个打电话"),
    ("卫生", "教室卫生被扣分了，班主任说是后墙的纸团没人捡"),
    ("自习", "晚自习说话的太多，班主任让班长这周值到最后"),
    ("手机", "课上被收了两台手机，班主任说考完再还"),
    ("跑操", "跑操口号不齐被记了名字，班主任让体育委员带头喊"),
    ("成绩", "月考排名下来了，班主任说这次班里平均分掉了两名"),
)


#: 班会固定落在第七节（16:20-17:05）
MEETING_SLOT_ID = "period_7"


def class_meeting_event(state: WorldState, d: Any, r: random.Random,
                        slot: Any = None) -> List[LifeEvent]:
    """周一下午第七节班会：班长主持、班主任在场，出「本周班级问题」。

    非周一返回空；传了 slot 时只在第七节出。为什么必须能看时段：引擎是逐时段
    调用钩子的，只认星期几就会把同一场班会在一天里说三十遍（实测踩到过）。
    """
    ensure_class(state)
    day = _to_date(d)
    if day is None or day.weekday() != MEETING_WEEKDAY:
        return []
    if slot is not None and _slot_id(slot) != MEETING_SLOT_ID:
        return []

    monitor = (by_role(state, ROLE_MONITOR) or [None])[0]
    teacher = _teacher(state)
    rules = getattr(state, "rules", None)
    lates = int(getattr(rules, "late_count", 0) or 0)
    violations = int(getattr(rules, "violation_count", 0) or 0)

    topic, line = choice(r, _MEETING_TOPICS)
    lead = monitor.name if monitor is not None else "班长"
    text = "班会，%s站在讲台上念本周问题：%s。" % (lead, line)
    if lates:
        text += "纪律本上记了 %d 次迟到。" % lates
    if violations:
        text += "违纪记了 %d 条。" % violations

    events = [_mk_event(
        state, scene="meeting", cm=(monitor or roster(state)[0]),
        text=text, valence=jitter(r, -0.35, -0.05),
        effect={"stress": 0.03, "mood": -0.02, "focus": 0.02},
        tags=("班级", "班会", "制度"),
        meta={"klass": "class_meeting", "anomaly": "teacher_talk", "slot": "meeting",
              "topic": topic, "late": lates, "violation": violations},
        weight=1.4, kind="制度", post="班会",
    )]
    events.append(_mk_event(
        state, scene="meeting", cm=(monitor or roster(state)[0]),
        text=choice(r, (
            "%s在班会上补了一句「有问题现在说」，教室里没人吭声" % teacher,
            "班会后半段%s让大家提意见，提了两条都是关于作业量的" % teacher,
            "%s把下周的月考时间写在黑板上，写完把粉笔放下了" % teacher,
        )),
        valence=jitter(r, -0.30, 0.05),
        effect={"stress": 0.025, "focus": 0.01},
        tags=("班级", "班会"),
        meta={"klass": "class_meeting_teacher", "anomaly": "none", "slot": "meeting",
              "teacher": teacher},
        weight=1.2, kind="制度", post="班会",
    ))
    return events


# ================================================================ 十、快照

def snapshot(state: WorldState) -> Dict[str, Any]:
    """WebUI 用的班级视图：名单、职务、这周的值日表。"""
    ensure_class(state)
    people = _sorted_roster(state)
    today = _to_date(getattr(getattr(state, "meta", None), "last_tick", "")) or date.today()

    roles: Dict[str, Any] = {
        ROLE_MONITOR: [c.name for c in by_role(state, ROLE_MONITOR)],
        ROLE_STUDY: [c.name for c in by_role(state, ROLE_STUDY)],
        ROLE_LIFE: [c.name for c in by_role(state, ROLE_LIFE)],
        ROLE_NET: [c.name for c in by_role(state, ROLE_NET)],
        ROLE_HUMOR: [c.name for c in by_role(state, ROLE_HUMOR)],
        ROLE_REP: {str(c.subject): c.name for c in by_role(state, ROLE_REP)},
    }
    net = net_admin(state)
    humor = humor_leader(state)
    crew = duty_today(state, today)
    return {
        "size": len(people),
        "today": today.isoformat(),
        "weekday": today.weekday(),
        "big_cleaning": is_big_cleaning(today),
        "roster": [
            {
                "seat_no": int(c.seat_no), "name": c.name, "role": c.role,
                "gender": c.gender,
                "subject": c.subject, "style": c.style,
                "ability": round(float(c.ability), 3),
                "closeness": round(float(c.closeness), 3),
                "note": c.note,
            }
            for c in people
        ],
        #: 男女各几个人（含「我」）。WebUI 直接照着显示，不用自己数。
        "gender": {
            GENDER_FEMALE: sum(1 for c in people if c.gender == GENDER_FEMALE),
            GENDER_MALE: sum(1 for c in people if c.gender == GENDER_MALE),
        },
        "roles": roles,
        "net_style": (net.style if net is not None else ""),
        "humor": (humor.name if humor is not None else ""),
        "duties": {
            "today": [c.name for c in crew],
            "today_seats": [int(c.seat_no) for c in crew],
            "week": duty_week(state, today),
        },
    }


__all__ = [
    "CLASS_SIZE", "DUTY_PER_DAY", "DUTY_EPOCH", "DUTY_SLOT_ID", "MEETING_SLOT_ID",
    "BIG_CLEANING_WEEKDAY", "MEETING_WEEKDAY",
    "DUTY_WEEKDAYS", "DUTY_WEEKDAYS_HARD", "REP_SUBJECTS", "RESERVED_NAMES", "SELF_NOTE",
    "ROLE_MONITOR", "ROLE_STUDY", "ROLE_LIFE", "ROLE_REP", "ROLE_NET", "ROLE_HUMOR", "ROLE_NORMAL",
    "NET_QUIET", "NET_SHOWOFF", "HUMOR_STYLE", "UNKNOWN_PRONOUN",
    "FEMALE_COUNT", "MALE_COUNT", "CLASSMATE_CLOSENESS_CAP_FEMALE", "CLASSMATE_CLOSENESS_CAP_MALE",
    "ensure_class", "roster", "by_role", "rep_of", "net_admin", "humor_leader", "is_self",
    "duty_today", "duty_week", "is_big_cleaning",
    "maybe_event", "cleaning_event", "class_meeting_event", "snapshot",
]
