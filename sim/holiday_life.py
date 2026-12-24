# -*- coding: utf-8 -*-
"""春节事件链与假期收心节点（v1.2.0）。

挂在校历 `holiday_phase` 和春节日期表上，只在寒假里的除夕前到初六这一段触发：
- 走读初中/高中走完整链：年前扫除、年货采买、除夕贴春联与守岁、初一拜年收压岁钱、
  初二走亲戚、初三亲戚串门、初六收心。
- 大学按设计降级成「返乡与家里过年」：保留扫除/年货/春联/年夜饭（在 meals 里）/拜年与收心，
  不排初三亲戚盘问和初二串亲戚应酬，初二换成在家陪爸妈过年。

红线遵守：
- 纯函数式生成，随机只从传入的 `r` 或 `rng_for` 来，确定性重放一致；
- 不碰金钱缩放暗坑：压岁钱直接加进 `needs.money` 整数，并在 meta 记 `hongbao`（不放 `money` 键）；
- 去重账记在 `state.evolution["holiday_cny"]`（只存当天已发 key），跨天自动重置；
- 不进 LLM 叙事队列（meta `narrate=False` 且由 world 放进 `extra`），保证「说了什么菜/收了多少钱」不被改写。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Tuple

try:
    from ..core import calendar as calendar_mod
    from ..core import clock as clock_mod
    from ..core.models import LifeEvent
    from ..core.rng import rng_for
except ImportError:  # pragma: no cover - 单测/冒烟以插件目录为根
    from core import calendar as calendar_mod
    from core import clock as clock_mod
    from core.models import LifeEvent
    from core.rng import rng_for

__all__ = ["on_slot"]

#: 事件文案（按池抽，不放任何学校场景禁词）
_SWEEP_TEXTS: Tuple[str, ...] = (
    "年前大扫除，把窗台缝里的灰和鞋柜顶擦了个遍，抹布洗了四五回，妈妈检查完才点头。",
    "轮到她负责年终扫除的窗户玻璃和茶几底下，擦完胳膊酸得抬不起来，沙发缝里还扫出两枚硬币。",
    "家里扫尘，她被分去洗窗帘和擦门框，站在凳子上够了半天，下来时头发上落了一层灰。",
)
_SHOPPING_TEXTS: Tuple[str, ...] = (
    "跟老妈去年货街挤了一圈，左手拎着砂糖橘，右手抱着一大袋瓜子和糖果，袋子勒得手心生疼。",
    "陪家里采购年货，人山人海的，妈妈挑腊肠和干货，她蹲在零食摊前抓了好几把话梅和果冻。",
    "出门买年货，春联摊子红彤彤一片，顺便买了过年要贴的小福字，回来一路都在躲人手里的炮仗纸。",
)
_COUPLETS_TEXTS: Tuple[str, ...] = (
    "除夕贴春联，她站在凳子上对齐门框，妈妈在底下喊「左边高了、再往右一点」，浆糊沾了一手。",
    "把大门擦干净贴福字和春联，贴歪了一点被家里重新撕下来重贴，边角还是有点翘。",
)
_SHOU_SUI_TEXTS: Tuple[str, ...] = (
    "除夕守岁，电视里春晚的声音当背景，一家人围着茶几剥橘子、嗑瓜子，她抢了一晚上群里的红包，眼皮直打架也没先去睡。",
    "年夜饭后收拾完碗筷接着守岁，窗外零星放烟花，她跟家里的小孩挤在沙发上看节目，看到一半差点睡着。",
)
_BAINIAN_SCHOOL: Tuple[str, ...] = (
    "大年初一换上新衣服给长辈拜年，说了一堆吉祥话，领到压岁钱红包时嘴甜得不得了。",
    "初一被妈妈拉去给家里人挨个拜年，家族群里红包雨下了一轮，她手速快抢了好几次。",
)
_BAINIAN_COLLEGE: Tuple[str, ...] = (
    "初一早上给爸妈拜了年，又在家族群里发了条拜年消息，顺手跟大学室友互发了个小红包。",
    "大年初一在家收长辈红包，手机里的同学群和寝室群聊了一上午拜年话题，年味热热闹闹的。",
)
_DAY2_SCHOOL: Tuple[str, ...] = (
    "初二跟着爸妈出门走亲戚拜年，一进门就被塞了满口袋的糖果和橘子，饭桌上被舅舅拉着问东问西。",
    "初二走亲戚，亲戚家的小孩满屋子跑，她被拽着陪玩，好不容易躲到阳台上透了口气。",
)
_DAY2_COLLEGE: Tuple[str, ...] = (
    "初二没出去串亲戚，一家人在家过年，下午一起嗑瓜子看老电影，茶几上的果盘没空过。",
    "年初二留在家里陪爸妈，妈妈炸了一盘春卷和丸子，她负责吃和洗碗，清闲得很。",
)
_REL_SENIOR: Tuple[str, ...] = (
    "初三家里来了几拨亲戚，刚坐下就有人问她期末考了多少分，她含糊应了两句，借故去厨房端水果躲开了。",
    "初三招待客人，她负责端茶倒水，表姐家的小孩看上了她桌上的摆件，软磨硬泡了半天才哄好。",
)
_REL_JUNIOR: Tuple[str, ...] = (
    "初三亲戚来串门，表弟一进门就要抢她的零食，两个人在沙发上闹成一团，被妈妈一人训了一句。",
    "初三家里吃饭坐了一大桌人，她被安排跟几个小孩坐一桌，一边护着自己的鸡翅一边听大人聊天。",
)
_SHOUXIN_SCHOOL: Tuple[str, ...] = (
    "初五过完，年算是过完了。她把搭在椅背上的校服外套收进柜子，心里有点发虚：假期怎么这就要见底了。",
    "初六了，外面的鞭炮声少了很多。她翻了翻桌上堆着的假期东西，提不起劲收拾，只想让假期再拖几天。",
)
_SHOUXIN_COLLEGE: Tuple[str, ...] = (
    "初五过了，年味淡下来。她开始想开学回校那天要收拾哪些行李，家里的特产也想塞几包带走。",
    "初六在家吃了顿清淡的剩菜翻新饭，假期过到这里，已经能听见开学倒计时的声音了。",
)
_SUMMER_WIND: Tuple[str, ...] = (
    "暑假只剩最后十天了，风扇吹出来的风还是热的，她看着日历上快到的开学日期发了会儿呆。",
)


def _pick_text(pool: Tuple[str, ...], r: Any) -> str:
    seq = list(pool)
    try:
        idx = int(r.randrange(len(seq))) if hasattr(r, "randrange") else int(r.random() * len(seq))
    except Exception:  # noqa: BLE001
        idx = 0
    return seq[max(0, min(len(seq) - 1, idx))]


def _start_min(slot: Any) -> int:
    try:
        v = int(getattr(slot, "start_min", 0))
        return v
    except (TypeError, ValueError):
        pass
    m = getattr(slot, "start", None)
    if isinstance(m, (tuple, list)) and m:
        return int(m[0]) * 60 + (int(m[1]) if len(m) > 1 else 0)
    return 0


def _slot_kind(slot: Any) -> str:
    return str(getattr(slot, "kind", "") or "")


def _hongbao_amount(state: Any, day: date) -> int:
    """压岁钱金额：同种子同年份恒定，500 元上下取整（走独立随机流，不受抽奖影响）。"""
    seed = int(getattr(getattr(state, "meta", None), "seed", 0) or 0)
    hr = rng_for(seed, "cny-hongbao-%d" % day.year)
    return int(200 + 50 * hr.randrange(9))  # 200 ~ 600 元，50 一档


def _build_event(state: Any, slot: Any, day: date, *, key: str, text: str,
                 kind: str, valence: float, weight: float, tags: Tuple[str, ...],
                 actors: Tuple[str, ...], extra_meta: Optional[Dict[str, Any]] = None) -> LifeEvent:
    start_min = _start_min(slot)
    at = (datetime.combine(day, time.min) + timedelta(minutes=min(1439, start_min + 10))).isoformat()
    meta: Dict[str, Any] = {
        "home": True,
        "place": "家",
        "holiday_phase": calendar_mod.holiday_phase(day) or "",
        "holiday_cny": key,
        "narrate": False,
    }
    if extra_meta:
        meta.update(extra_meta)
    return LifeEvent(
        at=at,
        slot=str(getattr(slot, "id", "") or ""),
        kind=kind,
        subject=None,
        actors=list(actors),
        valence=float(valence),
        text=text,
        tags=list(tags),
        meta=meta,
        weight=float(weight),
    )


def on_slot(state: Any, slot: Any, r: Any, *, day: Optional[date] = None,
            stage: Optional[str] = None) -> List[LifeEvent]:
    """时段钩子：命中春节链当天且该时段合适时，产 0 或 1 条事件。"""
    if slot is None or calendar_mod.holiday_phase(day or _state_day(state)) is None:
        return []
    d = day or _state_day(state)
    offset = calendar_mod.cny_offset(d)
    school = str(stage or "") not in ("college", "university")

    # 候选：(key, 是否晚间专用, 构造器)
    candidates: List[Tuple[str, str]] = []  # (key, mode)  mode: any_free / pm_free / night_free
    if offset == -3:
        candidates.append(("sweep", "any_free"))
    elif offset == -2:
        candidates.append(("shopping", "any_free"))
    elif offset == -1:
        candidates.extend([("couplets", "day_free"), ("shou_sui", "night_free")])
    elif offset == 0:
        candidates.append(("bai_nian", "any_free"))
    elif offset == 1:
        candidates.append(("day2", "any_free"))
    elif offset == 2 and school:
        candidates.append(("relatives", "any_free"))
    elif offset == 5:
        candidates.append(("shouxin", "any_free"))

    if calendar_mod.holiday_name(d) == "暑假" and calendar_mod.holiday_phase(d) == calendar_mod.HOLIDAY_WINDDOWN:
        wind_start = date(d.year, 7, 10) + timedelta(days=40)
        if d == wind_start:
            candidates.append(("summer_wind", "any_free"))

    if not candidates:
        return []

    s_kind = _slot_kind(slot)
    s_min = _start_min(slot)
    if s_kind != clock_mod.KIND_FREE:
        return []

    evo = getattr(state, "evolution", None)
    if not isinstance(evo, dict):
        return []
    today_iso = d.isoformat()
    ledger = evo.get("holiday_cny")
    if not isinstance(ledger, dict) or ledger.get("date") != today_iso:
        ledger = {"date": today_iso, "keys": []}
        evo["holiday_cny"] = ledger
    fired = ledger.setdefault("keys", [])
    if not isinstance(fired, list):
        fired = []
        ledger["keys"] = fired

    for key, mode in candidates:
        if key in fired:
            continue
        # 假期作息表开头的 free_night 在 00:00（昨夜入睡前的跨零点尾巴），
        # 白天事件必须在 08:00~22:00 的自由段里发生，不能落到凌晨 0 点。
        if mode != "night_free" and not (8 * 60 <= s_min < 22 * 60):
            continue
        if mode == "day_free" and s_min >= 18 * 60:
            continue
        if mode == "night_free" and s_min < 19 * 60:
            continue

        text = ""
        kind = "生活"
        valence = 0.25
        weight = 1.4
        tags: Tuple[str, ...] = ("假期", "春节")
        actors: Tuple[str, ...] = ()
        extra: Dict[str, Any] = {"photo_scene": "holiday"}

        if key == "sweep":
            text = _pick_text(_SWEEP_TEXTS, r)
            valence, weight, actors = -0.05, 1.1, ("妈妈",)
            tags = ("假期", "家务", "大扫除")
            extra = {}
        elif key == "shopping":
            text = _pick_text(_SHOPPING_TEXTS, r)
            valence, weight, actors = 0.30, 1.3, ("妈妈",)
            tags = ("假期", "年货")
        elif key == "couplets":
            text = _pick_text(_COUPLETS_TEXTS, r)
            valence, weight, actors = 0.40, 1.5, ("妈妈",)
            tags = ("假期", "春联", "除夕")
        elif key == "shou_sui":
            text = _pick_text(_SHOU_SUI_TEXTS, r)
            valence, weight, actors = 0.55, 1.6, ("妈妈",)
            tags = ("假期", "除夕", "守岁")
        elif key == "bai_nian":
            amount = _hongbao_amount(state, d)
            n = getattr(state, "needs", None)
            if n is not None and hasattr(n, "money"):
                try:
                    n.money = round(float(n.money) + amount, 2)
                except (TypeError, ValueError):
                    pass
            base_text = _pick_text(_BAINIAN_SCHOOL if school else _BAINIAN_COLLEGE, r)
            text = "%s 红包到手 %d 元，压岁钱自己收进了口袋。" % (base_text, amount)
            kind, valence, weight = "关系", 0.75, 1.9
            tags = ("假期", "春节", "拜年", "压岁钱")
            actors = ("妈妈",)
            extra = {"photo_scene": "holiday", "hongbao": amount}
            if n is not None and hasattr(n, "money"):
                extra["money_left"] = round(float(n.money), 2)
        elif key == "day2":
            text = _pick_text(_DAY2_SCHOOL if school else _DAY2_COLLEGE, r)
            kind, valence, weight = "关系", 0.28, 1.5
            tags = ("假期", "春节", "走亲戚" if school else "回家过年")
            actors = ("妈妈",) if school else ("妈妈", "爸爸")
            if not school:
                extra = {}
        elif key == "relatives":
            pool = _REL_SENIOR if str(stage or "senior") == "senior" else _REL_JUNIOR
            text = _pick_text(pool, r)
            kind, valence, weight = "关系", -0.10 if str(stage or "senior") == "senior" else 0.05, 1.45
            tags = ("假期", "春节", "亲戚")
            actors = ("妈妈", "亲戚")
            extra = {}
        elif key == "shouxin":
            text = _pick_text(_SHOUXIN_SCHOOL if school else _SHOUXIN_COLLEGE, r)
            kind, valence, weight = "心情", -0.18, 1.35
            tags = ("假期", "收心")
            extra = {}
        elif key == "summer_wind":
            text = _pick_text(_SUMMER_WIND, r)
            kind, valence, weight = "心情", -0.10, 1.2
            tags = ("假期", "收心")
            extra = {}

        fired.append(key)
        return [_build_event(
            state, slot, d, key=key, text=text, kind=kind, valence=valence,
            weight=weight, tags=tags, actors=actors, extra_meta=extra,
        )]
    return []


def _state_day(state: Any) -> date:
    raw = str(getattr(getattr(state, "meta", None), "last_tick", "") or "")[:10]
    try:
        return date.fromisoformat(raw)
    except ValueError:
        # 禁 wall-clock：拿不到模拟日期时回一个固定远古日期（非假期，不产生事件）
        return date(2000, 1, 1)
