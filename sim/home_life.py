# -*- coding: utf-8 -*-
"""离校之后的自由时间：现在由 core/intent 决定「她想做什么」，这里只负责把决定写出来。

和上一版的差别（也是「体制化」被抱怨的根因）：

- 上一版：按趋势标签筛句子池 → 随机抽一句 → 写完就忘。没有连续性、没有偏好、
  没有「昨天没做完今天接着做」，刷两小时手机和刷两分钟是同一句话。
- 这一版：core/intent.decide() 先过**硬闸门**（饿/累/压力），再看**有没有没做完的念头**，
  再给候选**打分**（偏好滑动平均、兴趣契合、今天已经花了多少、时段与精力），
  只定「下一件」，做完把进度、享受度、平衡账落回去。

这里保留的是**句子库**：决定说的是「做什么」，具体那句话从这里取（线程类由
intent.compose 现写）。库里刻意没有「晚自习」「宿舍」「查房」「食堂」——
那些只属于在校时段。

确定性照旧：随机数由调用方（引擎按 种子+日期+时段+盐 派生）传入，
同种子两次推演逐字节一致。
"""
from __future__ import annotations

import random
from typing import Any, List, Optional, Tuple

try:
    from ..core import intent as intent_mod
    from ..core.models import LifeEvent, WorldState
    from . import game_flavor, evolution as evolution_mod
except ImportError:  # pragma: no cover - 单测以插件目录为根
    from core import intent as intent_mod
    from core.models import LifeEvent, WorldState
    from sim import game_flavor, evolution as evolution_mod

try:
    from ..core import calendar as calendar_mod
except ImportError:
    from core import calendar as calendar_mod

try:
    from . import student_flavor
except ImportError:  # 插件目录作为 sys.path 根的单测
    try:
        from sim import student_flavor
    except ImportError:  # 句库缺席时仍能退回原池，不挡住基本生活
        student_flavor = None


#: 一个候选：(标签, 文本, 触发条件, 适用时段)。时段为空表示任何时段都行。
#: 第一个标签就是「这类事」的名字——core/intent 按活动种类来这里取句子。
_POOL: Tuple[Tuple[str, str, Tuple[str, ...], Tuple[str, ...]], ...] = (
    # ---- 歇着 / 累
    ("tired", "趴床上刷了会儿手机，眼皮一直在打架", ("tired",), ("evening", "late")),
    ("tired", "洗完澡就躺下了，本来只想歇十分钟", ("tired",), ("evening", "late")),
    ("tired", "在沙发上歪着，遥控器在手里一直没换台", ("tired",), ("afternoon", "evening")),
    ("tired", "把闹钟全关了，翻个身又睡了半小时", ("tired",), ("morning",)),
    ("low", "没什么想干的，就躺着看天花板", ("low",), ("any",)),
    ("low", "刷到一个很戳的视频，看了两遍就划走了", ("low",), ("any",)),
    ("low", "把窗帘拉开一半，光进来了一点，也没起来", ("low",), ("morning", "noon")),
    ("quiet", "坐着听楼下的车声，什么也没做", ("any",), ("afternoon", "evening")),
    ("quiet", "窗户开着，风把桌上的一张纸吹到了地上", ("any",), ("morning", "afternoon")),
    ("quiet", "翻了两页小说，灯有点暗", ("any",), ("evening", "late")),
    ("noon", "躺在沙发上，手机盖在脸上", ("any",), ("noon",)),
    ("noon", "把椅子搬到窗边，晒着太阳发了会儿呆", ("any",), ("noon",)),
    ("late", "灯只开了一盏，屋里比外面安静", ("any",), ("late",)),
    ("late", "明明困了，还是又刷了十分钟手机", ("any",), ("late",)),
    # ---- 刷手机
    ("phone", "刷了一会儿短视频，回过神已经过了半小时", ("any",), ("any",)),
    ("phone", "躺床上划手机，划到一条讲冷知识的看了半天", ("any",), ("evening", "late")),
    # ---- 找吃的
    ("hungry", "翻了翻冰箱，最后下了碗面", ("hungry",), ("evening", "late", "noon")),
    ("hungry", "煮了个蛋，就着剩饭吃了", ("hungry",), ("noon", "evening")),
    ("hungry", "在楼下小卖部买了个面包，边走边吃", ("hungry",), ("morning", "afternoon")),
    ("hungry", "吃了半个西瓜，勺子挖到最底下那点最甜", ("hungry",), ("afternoon", "evening")),
    ("hungry", "点了份外卖，等了四十分钟才到", ("hungry",), ("evening", "late")),
    # ---- 补作业
    ("study", "摊开练习册，把今天没弄懂的那道题又推了一遍", ("any",), ("afternoon", "evening")),
    ("study", "把卷子错题抄进本子里，抄到一半手有点酸", ("any",), ("evening", "late")),
    ("study", "对着答案改作业，改到第三处才发现自己想错了", ("any",), ("afternoon", "evening", "noon")),
    ("study", "背了二十分钟单词，背完发现忘了前十个", ("any",), ("morning", "evening")),
    ("study", "把明天要交的作业先写完了，心里踏实了一点", ("any",), ("evening", "afternoon")),
    # ---- 兴趣
    ("hobby", "翻出没拼完的模型，一坐就是一个多小时", ("hobby",), ("afternoon", "evening")),
    ("hobby", "画了半页，笔顺着走，时间过得很快", ("hobby",), ("afternoon", "evening")),
    ("hobby", "看了两集剧，剧情没什么意思，但还是看完了", ("hobby",), ("evening", "late")),
    ("hobby", "把上次没打完的那局打完了，输了", ("hobby",), ("afternoon", "evening")),
    ("hobby", "翻了两页小说，看到一半忘了前面讲到哪", ("hobby",), ("late",)),
    # ---- 找人说话
    ("chat", "在群里跟同学闲扯了几轮，聊到有人发作业答案", ("any",), ("evening", "late", "afternoon")),
    ("chat", "给同桌发了条消息，问她周末有没有空", ("any",), ("afternoon", "evening")),
    ("chat", "跟家里人说笑了几句，比白天在学校轻松", ("good",), ("evening", "noon")),
    # ---- 家务
    ("home", "倒了杯水，顺手把碗洗了", ("any",), ("noon", "evening")),
    ("home", "把晾在外面的衣服收了，叠得歪歪扭扭", ("any",), ("afternoon", "evening")),
    ("home", "把桌上的东西全归位了一遍", ("any",), ("any",)),
    ("home", "电视开着，没人真的在看", ("any",), ("evening", "noon")),
    # ---- 出门
    ("outdoors", "出门绕小区走了两圈，回来时手里多了根冰棍", ("any",), ("afternoon", "evening")),
    ("outdoors", "下楼扔垃圾，顺便在楼下站了一会儿", ("any",), ("morning", "afternoon", "evening")),
    ("outdoors", "戴上耳机在楼下走了一圈，风比屋里凉", ("any",), ("evening", "afternoon")),
    # ---- 心情不错
    ("good", "把歌单翻出来从头听，跟着哼跑调了", ("good",), ("afternoon", "evening")),
    ("good", "心情不错，把桌上的东西全归位了一遍", ("good",), ("any",)),
    # ---- 上午
    ("morning", "起来先灌了半杯水，头发翘着一撮", ("any",), ("morning",)),
    ("morning", "太阳已经晒到桌角了，才想起来还没吃早饭", ("any",), ("morning",)),
)

#: 游戏里抽到的居家运动描述也进句子池（只取居家成立的句子，见 sim/game_flavor.py）。
_POOL = _POOL + game_flavor.sports_pool()


def _period_of(slot: Any) -> str:
    """这个自由时段落在一天里的哪一段（单一真源在 core/intent）。"""
    return intent_mod.period_of(slot)


def _trends(state: WorldState) -> List[str]:
    """把此刻的状态折成几个趋势标签。阈值只用来挑池子，不写进数值。"""
    n = state.needs
    tags: List[str] = []
    if float(n.fatigue) >= 0.55 or float(n.sleep_debt) >= 0.55:
        tags.append("tired")
    if float(n.hunger) >= 0.45:
        tags.append("hungry")
    if float(n.stress) >= 0.55:
        tags.append("stress")
    if float(n.mood) <= 0.42:
        tags.append("low")
    if float(n.mood) >= 0.62:
        tags.append("good")
    try:
        top = state.self_state.top_interests(1)
    except Exception:  # noqa: BLE001
        top = []
    if top and float(top[0][1]) >= 0.35:
        tags.append("hobby")
    return tags


def _recent_texts(state: WorldState, limit: int = 14) -> set:
    """最近说过的事，别一天里重复三遍「刷了会儿手机」。"""
    out = set()
    try:
        rows = list(getattr(state, "recent", []) or [])[-limit:]
    except Exception:  # noqa: BLE001
        return out
    for row in rows:
        text = row.get("text") if isinstance(row, dict) else getattr(row, "text", "")
        if isinstance(text, str) and text.strip():
            out.add(text.strip())
    return out


#: 假期专属生活句池：(tags, periods, 文案)。贴春联类只在腊月廿八到初一前后进入候选。
_HOLIDAY_LINES = (
    (("home", "chores"), ("morning", "afternoon"), "跟妈妈一起把春联贴上了门框，浆糊抹多了往下滴，她拿报纸垫在底下接。"),
    (("home", "chores"), ("morning", "afternoon"), "剪了张小福字贴在窗户玻璃上，揭下来重贴了两回，玻璃上留了一小块胶带印。"),
    (("home", "hobby", "rest"), ("noon", "afternoon", "evening"), "窝在沙发上烤火，身上盖着毯子，手机玩没电了才挪到插座旁边接着躺。"),
    (("home", "rest"), ("afternoon", "evening", "late"), "窗外风刮得呼呼响，屋里暖气烘得人发懒，她把脚缩进袖子管里看剧。"),
    (("outdoors",), ("morning", "afternoon"), "跟家里去逛年货市场，摊位前挤得转不开身，回来拎着一兜砂糖橘和瓜子。"),
    (("outdoors",), ("morning", "afternoon"), "约了同学出门逛街，从街头聊到街尾，在路边小摊上一人吃了一串糖葫芦。"),
    (("outdoors",), ("afternoon",), "和死党约着去逛超市囤年货零食，推着购物车抢特价薯片，出来一人拎一个大袋子。"),
    (("home", "chat"), ("noon", "afternoon", "evening"), "跟表弟在家抢最后一块排骨，用筷子打架，最后一人一半谁也不服谁。"),
    (("home", "chat"), ("afternoon", "evening"), "家里小孩多，沙发被占满了，她抢了个靠垫垫在腰后，缩在角落剥砂糖橘。"),
    (("hungry",), ("noon", "afternoon", "evening"), "从厨房橱柜里翻出过年囤的坚果和糖果，抓了一大把回房间，边嚼边玩手机。"),
    (("chat",), ("evening", "late", "afternoon"), "同学群里在约年后哪天出来聚，消息刷得飞快，她插了几句话又去抢家族群红包了。"),
)
_CNY_WINDOW_TAGS = ("跟妈妈一起把春联贴上了门框，浆糊抹多了往下滴，她拿报纸垫在底下接。",
                    "剪了张小福字贴在窗户玻璃上，揭下来重贴了两回，玻璃上留了一小块胶带印。")


def _holiday_candidates(day_iso: str, period: str, tag: str, wanted: set) -> List[str]:
    try:
        from datetime import date as _d
        day = _d.fromisoformat(str(day_iso)[:10])
    except (TypeError, ValueError):
        return []
    if not calendar_mod.holiday_name(day):
        return []
    off = calendar_mod.cny_offset(day)
    out: List[str] = []
    for tags, periods, text in _HOLIDAY_LINES:
        if text in _CNY_WINDOW_TAGS and (off is None or not (-2 <= off <= 0)):
            continue
        if period not in periods and "any" not in periods:
            continue
        if tag in tags or (set(tags) & wanted):
            out.append(text)
    return out


def _pick_sentence(state: WorldState, decision: Any, period: str,
                   r: random.Random, *, stage: str = "senior", place: str = "家",
                   day: str = "", home: bool = True) -> str:
    """按决定的活动种类取一句具体的话。同一件事不连着说两遍。"""
    used = _recent_texts(state)
    wanted = set(getattr(decision, "pool_tags", ()) or ())
    tag = str(getattr(decision, "tag", "") or "")
    if home and day:
        h_pool = [t for t in _holiday_candidates(day, period, tag, wanted) if t not in used]
        if h_pool and r.random() < 0.45:
            return str(r.choice(h_pool))
    if student_flavor is not None:
        try:
            fresh = student_flavor.pick_idle_line(stage, tuple(wanted), period, place, r, used)
            if fresh:
                return fresh
        except Exception:
            pass
    pool = [
        item for item in _POOL
        if item[0] in wanted
        and ("any" in item[3] or period in item[3])
        and item[1] not in used
    ]
    if not pool:
        pool = [item for item in _POOL
                if item[0] in wanted and ("any" in item[3] or period in item[3])]
    if not pool:
        pool = [item for item in _POOL if "any" in item[3] and item[1] not in used]
    if not pool:
        pool = [item for item in _POOL if "any" in item[3]]
    if not pool:
        return "发了会儿呆"
    if period == "morning":
        pool = [item for item in pool if "清晨" not in item[1]]
    return str(r.choice(pool)[1])


def generate(state: WorldState, slot: Any, r: random.Random,
             *, now_iso: str = "", place: str = "家",
             minutes: Optional[int] = None, home: bool = True,
             stage: str = "senior", difficulty: str = "normal",
             environment: str = "home") -> List[LifeEvent]:
    """一个自由时段：定「下一件」并写成一句话。**至少一条**——「只会空闲」不是生活。

    决定由 core/intent 给（硬闸门 → 接续 → 候选打分 → 加权抽 → 硬校验），
    这里只负责把决定落成事件，并让结果回流到念头账里。
    """
    span = int(minutes if minutes is not None else getattr(slot, "minutes", 60) or 60)
    period = _period_of(slot)
    # 10:40 开始、跨到十二点的长自由段，收尾时已是饭点；别把“清早/早上”
    # 的闲话安在中午。决定仍用起始 period，只有闲句的环境时态跟着结束时刻走。
    flavor_period = period
    try:
        if period == "morning" and int(getattr(slot, "start_min", 0) or 0) < 11 * 60 and int(getattr(slot, "end_min", 0) or 0) >= 12 * 60:
            flavor_period = "noon"
    except (TypeError, ValueError):
        pass
    day = str(now_iso or "")[:10]
    ctx = intent_mod.Ctx(
        slot_id=str(getattr(slot, "id", "home")),
        minutes=span,
        period=period,
        place=place,
        home=bool(home),
        day=day,
        now_iso=now_iso,
        stage=stage,
        difficulty=difficulty,
        environment=environment,
    )
    try:
        intent_mod.ensure_wishes(state, day, r)
    except Exception:  # noqa: BLE001 - 念头清单坏了不该挡住生活
        pass

    try:
        decision = intent_mod.decide(state, ctx, r)
    except Exception:  # noqa: BLE001 - 决策层出错就退回「歇着」，永远有下一件
        rest = intent_mod.activity_of("rest")
        decision = intent_mod.Decision(tag="rest", label=rest.label, why="没想好做什么",
                                       pool_tags=rest.pool_tags, valence=rest.valence,
                                       weight=rest.weight, effects=dict(rest.effects))

    text = intent_mod.compose(decision, r) if decision.title else ""
    if not text:
        text = _pick_sentence(state, decision, flavor_period, r, stage=stage, place=place,
                              day=day, home=bool(home))
    problem = intent_mod.validate_activity(decision.tag, text, ctx)
    if problem:
        # 硬校验不通过：换成一句一定安全的话（发呆了事），活动标签也退回歇着
        rest = intent_mod.activity_of("rest")
        decision.tag = rest.tag
        decision.label = rest.label
        decision.thread_id = ""
        decision.title = ""
        text = "坐着发了会儿呆，什么也没想"

    decision.action = text
    try:
        intent_mod.settle(state, decision, ctx, r)
    except Exception:  # noqa: BLE001 - 账写不进去也要把这一天过下去
        pass

    # 真的动手做过，兴趣才会保温/升温；停在念头里不算体验。
    if decision.tag == "hobby" and not decision.gate:
        try:
            touch_tag = decision.interest or str((decision.to_meta().get("title") or ""))
            if touch_tag:
                evolution_mod.on_experience(state, None, max(0.08, float(decision.valence)), tag=touch_tag)
        except Exception:  # noqa: BLE001 - 温度回写失败不影响已记录的进度
            pass

    notebook = None
    try:
        flavor_day = day or str(getattr(getattr(state, "meta", None), "last_tick", "") or "")[:10]
        notebook = game_flavor.observe(state, decision.tag, r, day=flavor_day)
    except Exception:  # noqa: BLE001 - 手记解锁失败不该挡住生活
        notebook = None

    meta = {
        "scene": environment, "place": place, "free_time": True, "home": bool(home),
        "period": period, "trend": decision.tag,
        # 叙事层据此决定「这条要不要展开写成她自己的话」
        "narrate": True, "action": text,
    }
    meta.update(decision.to_meta())
    if notebook:
        meta["notebook"] = notebook
    return [LifeEvent(
        at=now_iso,
        slot=str(getattr(slot, "id", "home")),
        kind="生活",
        subject=None,
        actors=[],
        valence=float(decision.valence),
        text=text,
        tags=["生活", "自由时间", decision.tag] + (["校园", "初中" if stage == "junior" else "大学"] if stage != "senior" else []),
        meta=meta,
        weight=round(float(decision.weight), 2),
    )]


__all__ = ["generate", "_period_of", "_trends", "_recent_texts"]
