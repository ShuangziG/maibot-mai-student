# -*- coding: utf-8 -*-
"""作息快照：把世界状态摊成麦麦身体能直接吃的 get_life_state 形状。

身体把本插件当**第三个日程来源**（前两个是麦生活、麦织），每 5 分钟调一次
get_life_state，问三件事：她在干什么、下一步是什么、睡着的话几点醒。
本模块只做翻译，不推进世界、不落盘、不读存档。

七个 kind 是身体写死的枚举（它按 kind 定活动强度）：sleep / rest / break /
free / meal / class / study。clock 的时段 kind 恰好是同一套，所以不需要转换表；
但这里仍然显式核对一遍 —— 别的模块哪天加了第八种 kind，这里要立刻降级成
free，而不是把身体没见过的字符串甩过去。

三个刻意的决定：

1. **summary 必须带具体的菜名和运动名**。身体会拿 summary 过自己的食物/运动
   词表（food.parse_menu、style_for_exercise）：「食堂吃午饭：番茄炒蛋盖饭」
   能记到具体食材，「吃饭」只能按餐段随机配一份。
2. **sleep_phase 给不出就留空字符串**。我们只知道「她在睡」，不知道「睡多深」
   （没有分期数据）；写 awake 等于替身体宣布她醒着，会让它半夜把仿真拉回白天。
   身体自己会用 kind=sleep 折成 light_sleep，这里不需要也不该替它猜。
3. **sleep_until 要给成带时区的 ISO**：身体用它决定「几点叫醒」。跨午夜时
   要把整夜算成一段（23:30 的睡眠不是 24:00 结束，而是第二天 06:50）。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from functools import lru_cache
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:  # 宿主按包加载：<plugin>.interfaces.life_state
    from ..core import calendar as calendar_mod
    from ..core import clock, rhythm, timetable
    from ..core.rng import rng_for, weighted
    from ..sim import campus_runtime
    from ..sim import meals as meals_mod
except ImportError:  # pragma: no cover - 单测/冒烟以插件目录为根
    from core import calendar as calendar_mod
    from core import clock, rhythm, timetable
    from core.rng import rng_for, weighted
    from sim import campus_runtime
    from sim import meals as meals_mod

#: 身体认的七个 kind（见 麦麦身体-对外API.md 第三节）
KINDS: Tuple[str, ...] = ("sleep", "rest", "break", "free", "meal", "class", "study")

#: clock 的 kind 万一长出新值，映射到最接近的一档，别把未知字符串交给身体
_KIND_FALLBACK: Dict[str, str] = {
    "nap": "rest", "leisure": "free", "work": "study", "travel": "free",
}

#: 餐段 -> 中文叫法（写进 summary，身体按关键词认早餐/午餐/晚餐）
_MEAL_LABEL: Dict[str, str] = {"breakfast": "早饭", "lunch": "午饭", "dinner": "晚饭"}

#: 餐段 -> 菜池。菜名尽量用「主料+主食」的具体写法，身体的食物词表认得出来。
#: 与 sim/physiology 的 _MENU 同风格但各自持有一份：那是它私有的抽样池，
#: 我们从别人模块里抠私有常量会把两边的演化绑死（详见本轮报告的建议）。
_MEAL_DISH: Dict[str, Tuple[str, ...]] = {
    "breakfast": ("包子配豆浆", "煎饼果子", "牛奶和面包", "小米粥配咸菜",
                  "油条豆腐脑", "鸡蛋灌饼"),
    "lunch": ("番茄炒蛋盖饭", "红烧肉配米饭", "土豆炖牛肉", "青椒肉丝配米饭",
              "鸡腿饭", "香菇滑鸡饭", "蛋炒饭", "排骨面"),
    "dinner": ("西红柿鸡蛋面", "肉末茄子配米饭", "炒河粉", "水饺",
               "红烧鸡块", "卤肉饭", "酸辣粉", "牛肉面"),
}

#: 具体运动名。身体按关键词认程式（cardio/strength/yoga），所以这里只放
#: 它词表里有的词，写「活动一下」它是认不出来的。
_SPORTS: Tuple[str, ...] = ("打篮球", "打羽毛球", "打乒乓球", "跑步", "跳绳", "踢足球")

#: 课间/自由时间的细节（纯叙述用，身体不解析）
_BREAK_DETAILS: Tuple[str, ...] = (
    "去接了杯热水", "趴在桌上歇一会儿", "去小卖部买了包辣条",
    "站在走廊上吹风", "和同桌聊了两句",
)
_FREE_DETAILS: Tuple[str, ...] = (
    "写会儿作业", "翻了两页小说", "刷了会儿手机", "在院里走了走",
)
_STUDY_TASKS: Tuple[str, ...] = (
    "写作业", "刷数学题", "背单词", "整理错题", "做英语阅读",
)
_READING: Tuple[str, ...] = ("英语单词", "语文课文", "文言文")

# 以下只供大学/初中身体摘要；原高中词池和分支原样留给 senior。
_COLLEGE_BREAK_DETAILS: Tuple[str, ...] = (
    "去走廊接杯水，和室友聊两句", "站起来活动活动肩颈，看看远处",
    "去趟洗手间，回来顺便买瓶饮料", "在座位上歇一会儿，刷两条消息",
)
_COLLEGE_CLASSROOM_BUSY: Tuple[Tuple[str, str], ...] = (
    ("下课后去操场散步、投会儿篮，和室友聊聊天", "操场"),
    ("下课后回宿舍歇一会儿，收拾东西、和室友闲聊", "宿舍"),
    ("下课后去社团活动室转转，看看大家排练", "活动室"),
    ("下课后去图书馆翻翻闲书、听听歌", "图书馆"),
)
_COLLEGE_GAP_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("空档时间：在教学楼附近走走，接杯水透透气", "教学楼"),
    ("空档时间：去食堂小卖部买杯饮料，顺便歇歇脚", "食堂"),
    ("空档时间：回宿舍拿东西，坐下和室友聊了几句", "宿舍"),
)
_COLLEGE_HANGOUT_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("和室友出门逛吃：去校门口买杯奶茶，顺便探个新店", "校外"),
    ("去操场散散步，和同学吹着风聊聊天", "操场"),
    ("窝在宿舍和室友追综艺、聊天、开黑", "宿舍"),
    ("去社团活动室转转，跟着大家排练、说笑", "活动室"),
)
_COLLEGE_WEEKEND_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("周末慢节奏：窝在宿舍追剧、和室友闲聊，饿了再下楼觅食", "宿舍"),
    ("周末约室友出门逛逛：去小吃街觅食，顺便逛小店", "校外"),
    ("周末去图书馆找本闲书翻翻，悠闲坐一会儿", "图书馆"),
    ("周末去操场跑跑步、打打球，出出汗", "操场"),
)
_COLLEGE_DORM_DETAILS: Tuple[str, ...] = (
    "宿舍晚间自由：和室友卧谈、分享零食、互相斗图",
    "宿舍晚间自由：追剧、听歌、开黑，笑成一团",
    "宿舍晚间自由：收拾自己的小窝，和室友聊到兴起",
)
_JUNIOR_AFTERSCHOOL_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("放学后和同学在操场打球、追跑", "操场"),
    ("放学后去校门口小卖部买点零食，和同学边走边聊", "校外"),
    ("放学后和搭子去社团活动室练习、说笑", "活动室"),
    ("放学后和同桌慢慢走一圈，聊聊今天好玩的事", "操场"),
)
_JUNIOR_ACTIVITY_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("兴趣小组时间：画画、做手工，慢慢折腾自己的作品", "美术教室"),
    ("兴趣小组时间：练吉他、唱歌，和同学一起排练", "音乐教室"),
    ("兴趣小组时间：打篮球、羽毛球，在操场痛快出汗", "操场"),
    ("兴趣小组时间：机器人拼装、做小发明，和搭子研究得入迷", "科技活动室"),
)
_JUNIOR_WEEKEND_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("周末在家睡到自然醒，慢悠悠吃顿早饭，帮家里做点事", "家"),
    ("周末约同学去操场打球、骑车，玩到尽兴", "操场"),
    ("周末在家拼模型、画画、听歌，窝着也很惬意", "家"),
    ("周末和家里人出门逛逛，吃顿好吃的", "校外"),
)

#: 困难档周日返校后仍然在学校里的时段（其余时段按「在家」算）
_SCHOOL_SLOTS = frozenset({
    "return", "study_1", "break_evening", "study_2", "cleaning_daily",
    "wash", "dorm", "before_sleep", "sleep_late", "sleep",
})


# ---------------------------------------------------------------- 时间工具

def _iso(moment: datetime) -> str:
    """带时区的 ISO（秒级）。身体拿它对齐钟点，naive 时间会被它按本机时区猜。"""
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment.replace(microsecond=0).isoformat()


def _moment(day: date, minute: int, like: datetime) -> datetime:
    """在 day 这一天、第 minute 分钟构造时刻，时区跟 like 保持一致。"""
    base = datetime.combine(day, time(0, 0)) + timedelta(minutes=int(minute))
    if like.tzinfo is not None:
        # replace 而不是 astimezone：这里要的是「同一个时区下的这个墙上时间」
        return base.replace(tzinfo=like.tzinfo)
    return base


def _difficulty(state: Any) -> str:
    meta = getattr(state, "meta", None)
    return clock.normalize_difficulty(getattr(meta, "difficulty", None))


def _plan_of(state: Any, day: date) -> str:
    """这一天用哪张时段表。交给校历判断，节假日/周六补课/困难档周日返校都在它手里。"""
    if _stage_of(state) != "senior":
        return campus_runtime.plan_kind_for(state, day)
    return calendar_mod.day_plan_kind(day, state)


def _slots_of(state: Any, day: date, cfg: Any = None) -> Tuple[str, List[Any]]:
    """这一天用哪张表、铺出来是什么样。

    作息（几点起、今晚几点睡）必须和引擎算的是同一份，否则身体会按「学校作息」
    去判断她周末早上七点该醒着——查得到、但全是错的。
    """
    if _stage_of(state) != "senior":
        # 与 world/engine 同一入口：学段、校历/节假日、难度、动态作息一次取齐。
        plan = campus_runtime.plan_kind_for(state, day, cfg)
        return plan, list(campus_runtime.slots_for_day(state, day, cfg))
    plan = _plan_of(state, day)
    try:
        bounds = rhythm.bounds(state, day, cfg)
    except Exception:  # noqa: BLE001 - 作息层异常就退回静态表
        bounds = {}
    return plan, clock.slots_for_kind(plan, _difficulty(state), **bounds)


def _slot_at(slots: Sequence[Any], moment: datetime) -> Optional[Any]:
    """当前时刻落在哪个时段。表是平铺的，一定命中；空表返回 None。"""
    if not slots:
        return None
    minute = moment.hour * 60 + moment.minute
    for slot in slots:
        start = getattr(slot, "start_min", None)
        end = getattr(slot, "end_min", None)
        if start is None or end is None:
            continue
        if start <= minute < end:
            return slot
    return slots[-1]  # 24:00 整这一瞬间归最后一段


# ---------------------------------------------------------------- 课表

@lru_cache(maxsize=16)
def _week_signature(seed: int, difficulty: str, week_no: int) -> Tuple[Tuple[str, ...], ...]:
    """一周课表的指纹。缓存是因为身体每 5 分钟问一次，而排课不便宜。"""
    week = timetable.build_week(int(seed), str(difficulty), int(week_no))
    return timetable.week_signature(week)


def _subject_of(state: Any, day: date, slot: Any) -> Optional[str]:
    """这一节是什么课。非正课时段返回 None。"""
    if getattr(slot, "kind", "") != clock.KIND_CLASS:
        return None
    stage = _stage_of(state)
    if stage != "senior":
        # 初中用学段学科池，大学按专业/公共/选修，不能用高中 timetable 冒充。
        return campus_runtime.course_for(state, slot, stage=stage, day=day) or None
    period = getattr(slot, "period", None)
    if not isinstance(period, int):
        # 鸭子类型兜底：测试替身可能没有 period 属性，只有 id
        sid = str(getattr(slot, "id", ""))
        period = None
        if sid.startswith("period_"):
            try:
                period = int(sid[len("period_"):])
            except ValueError:
                period = None
    if not period:
        return None
    meta = getattr(state, "meta", None)
    career = getattr(state, "career", None)
    seed = int(getattr(meta, "seed", 0) or 0)
    week_no = int(getattr(career, "week_no", 1) or 1)
    signature = _week_signature(seed, _difficulty(state), week_no)
    weekday = day.weekday()
    if 0 <= weekday < len(signature):
        row = signature[weekday]
        if 0 < period <= len(row):
            return row[period - 1]
    return None


# ---------------------------------------------------------------- 描述

def _rng_of(state: Any, day: date, slot: Any) -> Any:
    """这个时段专用的随机流。同 seed + 同日期 + 同时段必然得到同一串，
    所以「5 分钟问一次」不会每次给出不同的菜名。"""
    meta = getattr(state, "meta", None)
    seed = int(getattr(meta, "seed", 0) or 0)
    return rng_for(seed, day.isoformat(), str(getattr(slot, "id", "")), "life_state")


def _pick(r: Any, pool: Sequence[Any]) -> Any:
    """等权抽一个。用 weighted 而不是 random.choice，是为了让本模块的随机
    只走 core/rng 这一条线（同一 seed 可重放）。"""
    return weighted(r, [(item, 1.0) for item in pool])


def _meal_key(slot: Any) -> str:
    """这个 meal 时段是哪一顿。优先看 id（时段表里就是 breakfast/lunch/dinner），
    认不出来才看中文名 —— 哪天加了夜宵时段也不会掉进 KeyError。"""
    sid = str(getattr(slot, "id", ""))
    if sid in _MEAL_LABEL:
        return sid
    name = str(getattr(slot, "name", "") or "")
    if "早" in name:
        return "breakfast"
    if "午" in name:
        return "lunch"
    return "dinner"


def _stage_of(state: Any) -> str:
    """身体和世界读同一份学段；旧存档缺字段仍按高中解释。"""
    try:
        return campus_runtime.stage_of_state(state)
    except Exception:  # noqa: BLE001 - 翻译层对旧/不完整状态保守回高中
        return "senior"


def _bounds_of(state: Any, day: date, cfg: Any = None) -> Dict[str, int]:
    try:
        return rhythm.bounds(state, day, cfg)
    except Exception:  # noqa: BLE001 - 与旧路径一致，作息层失败就走静态表
        return {}


def _meal_view(state: Any, stage: str, day: date) -> Any:
    """餐食规划只读所需的字段；显式 stage 避免存档字段缺失时误落回高中。"""
    meta = getattr(state, "meta", None)
    return SimpleNamespace(
        stage=stage, career=None, evolution=None,
        # 困难档周日返校属于中学的特殊日计划，难度必须随日期视图带给校历。
        meta=SimpleNamespace(stage=stage, last_tick=day.isoformat(),
                             difficulty=getattr(meta, "difficulty", "normal") or "normal",
                             seed=getattr(meta, "seed", 0)),
        needs=getattr(state, "needs", None),
    )


def _campus_meal_pair(state: Any, day: date, slot: Any, plan: str, difficulty: str,
                      stage: str, cfg: Any = None) -> Tuple[str, str]:
    """非高中餐段：与事件生成同一选餐器，场馆/菜名/预算约束一致。

    at_home 的权威判定使用传入的 day（而非可能还停在昨天的 meta.last_tick）。
    这里只做展示，不扣钱、不写回；同名同时段重复查询得到同一道菜。
    """
    view = _meal_view(state, stage, day)
    try:
        at_home = campus_runtime.meal_at_home(
            view, slot, stage=stage, difficulty=difficulty,
            bounds=_bounds_of(state, day, cfg),
        )
    except Exception:  # noqa: BLE001 - 旧/测试替身缺字段时按计划兜底
        at_home = plan == clock.PLAN_WEEKEND
    decided = meals_mod.plan_meal(view, slot, _rng_of(state, day, slot), at_home=at_home)
    venue = str(decided.get("venue") or "食堂")
    label = str(decided.get("label") or _MEAL_LABEL.get(_meal_key(slot), "饭"))
    dish = str(decided.get("name") or "")
    where = {"家": "在家", "食堂": "在食堂", "校外小店": "在校外小店"}.get(venue, "在%s" % venue)
    summary = "%s吃%s：%s" % (where, label, dish) if dish else "%s吃%s" % (where, label)
    return summary, venue


def _college_activity_pair(state: Any, day: date, slot: Any, plan: str, difficulty: str,
                           kind: str, subject: Optional[str], cfg: Any = None) -> Tuple[str, str]:
    """大学生活摘要与地点成对生成，避免「宿舍摸鱼」却报在操场。"""
    r = _rng_of(state, day, slot)
    sid = str(getattr(slot, "id", "") or "")
    name = str(getattr(slot, "name", "") or "")
    end_min = int(getattr(slot, "end_min", 0) or 0)
    at_home = plan == clock.PLAN_WEEKEND
    if kind == clock.KIND_SLEEP:
        if sid.startswith("sleep_late"):
            return "宿舍熄灯断电，准备睡觉", "宿舍"
        return "睡觉", "宿舍"
    if kind == clock.KIND_CLASS:
        if subject in ("体育", "大学体育"):
            return "体育课：%s" % _pick(r, _SPORTS), "操场"
        if not subject:
            return (name or "上课"), ("实验室" if "实验" in name else "教室")
        return "%s课" % subject, ("实验室" if "实验" in subject else "教室")
    if kind == clock.KIND_MEAL:
        return _campus_meal_pair(state, day, slot, plan, difficulty, "college", cfg)
    if kind == clock.KIND_REST:
        if sid == "wake":
            return _pick(r, ("起床洗漱，缓了缓才从床上爬起来", "起床洗漱，开启新的一天")), "宿舍"
        if sid == "wash":
            return "回宿舍洗漱，放松一下", "宿舍"
        if sid == "before_sleep":
            if end_min > 23 * 60 + 30:
                return "宿舍快到熄灯断电时间了，洗漱完准备睡觉", "宿舍"
            return "洗漱完准备睡觉", "宿舍"
        if sid == "nap":
            return _pick(r, ("回宿舍午休：躺床上眯一会儿", "午休时间：回宿舍歇个午觉")), "宿舍"
        return name or "在宿舍休息", "宿舍"
    if kind == clock.KIND_BREAK:
        if sid == "morning_exercise":
            return "早操晨跑：绕操场跑几圈", "操场"
        if sid == "activity":
            return "社团活动：和兴趣相投的同学一起玩", "活动室"
        return "课间：%s" % _pick(r, _COLLEGE_BREAK_DETAILS), "教学楼"
    if kind == clock.KIND_STUDY:
        # 当前大学时段表没有 study 槽；若上游旧替身送来，也按专注自习描述而不是晚自习。
        return "自习：%s" % _pick(r, ("整理课堂笔记", "安静看会儿书")), "图书馆"
    # free：夜间在宿舍，空档在校园，白天整块自由按活动/地点成对挑选。
    if sid.startswith("free_night"):
        if end_min >= clock.MINUTES_PER_DAY and end_min > 0:
            return "宿舍晚间自由：熄灯前追剧开黑，断电后躺着和室友卧谈", "宿舍"
        return _pick(r, _COLLEGE_DORM_DETAILS), "宿舍"
    if sid == "dorm":
        if end_min >= clock.MINUTES_PER_DAY and end_min > 0:
            return "宿舍晚间自由：熄灯前追剧开黑，断电后躺着和室友卧谈", "宿舍"
        return _pick(r, _COLLEGE_DORM_DETAILS), "宿舍"
    if sid in ("campus_gap_am", "campus_gap_late", "campus_gap_pm"):
        return _pick(r, _COLLEGE_GAP_PAIRS)
    if sid == "campus_free_pm":
        return _pick(r, _COLLEGE_CLASSROOM_BUSY)
    if sid == "library_evening":
        if difficulty == "easy":
            text = _pick(r, (
                "图书馆摸鱼时间：翻翻闲书、听会儿歌，发发呆",
                "图书馆里找了本小说，靠着窗慢慢看",
                "图书馆：看植物图鉴、随手涂两笔，安安静静放空",
            ))
        else:
            text = _pick(r, (
                "图书馆：安静看会儿专业书，整理课堂笔记",
                "图书馆：写点课堂笔记，翻翻喜欢的书",
            ))
        return text, "图书馆"
    if sid in ("free_morning", "free_forenoon", "free_afternoon", "free_dusk") or at_home:
        if at_home or sid.startswith("free_"):
            return _pick(r, _COLLEGE_WEEKEND_PAIRS)
    if sid == "evening_free":
        return _pick(r, _COLLEGE_HANGOUT_PAIRS)
    if sid in ("free_evening", "free_evening2"):
        return _pick(r, _COLLEGE_HANGOUT_PAIRS)
    if sid == "after_school":
        return _pick(r, _COLLEGE_CLASSROOM_BUSY)
    return _pick(r, _COLLEGE_HANGOUT_PAIRS)


def _junior_is_home(slot: Any, plan: str, difficulty: str) -> bool:
    """走读生在家、住校生在校；仅用于非餐段的物理地点。"""
    if plan == clock.PLAN_WEEKEND:
        return True
    sid = str(getattr(slot, "id", "") or "")
    start = int(getattr(slot, "start_min", 0) or 0)
    if plan == clock.PLAN_WEEKEND_RETURN:
        # 困难档周日：白天在家，16:30 左右返校，晚间在校园/宿舍。
        return start < 16 * 60 + 30
    if difficulty == "hard":
        return False
    if sid in ("sleep", "sleep_late", "wake", "breakfast", "home_evening",
               "wash", "before_sleep") or sid.startswith("free_night"):
        return True
    if sid in ("dinner", "free_evening", "free_evening2"):
        return difficulty == "easy"
    return False


def _junior_activity_pair(state: Any, day: date, slot: Any, plan: str, difficulty: str,
                          kind: str, subject: Optional[str], cfg: Any = None) -> Tuple[str, str]:
    r = _rng_of(state, day, slot)
    sid = str(getattr(slot, "id", "") or "")
    name = str(getattr(slot, "name", "") or "")
    home = _junior_is_home(slot, plan, difficulty)
    if kind == clock.KIND_SLEEP:
        return "睡觉", ("家" if home else "宿舍")
    if kind == clock.KIND_CLASS:
        if subject == "体育":
            return "体育课：%s" % _pick(r, _SPORTS), "操场"
        if not subject:
            return (name or "上课"), "教室"
        if subject in ("班会", "大扫除"):
            return subject, "教室"
        return "%s课" % subject, "教室"
    if kind == clock.KIND_MEAL:
        return _campus_meal_pair(state, day, slot, plan, difficulty, "junior", cfg)
    if kind == clock.KIND_STUDY:
        if sid == "morning_study":
            return "早读：读%s" % _pick(r, _READING), "教室"
        return "%s：%s" % (name or "自习", _pick(r, ("写写练习", "翻翻课本", "整理笔记"))), "教室"
    if kind == clock.KIND_BREAK:
        if sid == "activity":
            return _pick(r, _JUNIOR_ACTIVITY_PAIRS)
        if sid == "morning_exercise":
            return "早操跑步：跟着队伍绕操场跑几圈", "操场"
        if sid == "break_big":
            return "大课间：下楼跑操、跳操，活动一下筋骨", "操场"
        if sid == "arrive":
            if difficulty == "hard":
                return "到校交作业，准备早读", "教室"
            return "到校：收好书包，和同学打招呼", "教室"
        if sid == "prep":
            return "预备铃：回教室准备上课", "教室"
        if sid in ("exercise", "activity"):
            return "大课间活动课：%s" % _pick(r, _SPORTS), "操场"
        if sid == "break_evening":
            return "课间：%s" % _pick(r, ("到走廊吹吹风，和同学聊两句", "起身伸个懒腰，接杯水")), "教学楼"
        return _pick(r, (
            "课间：去走廊接杯水，和同学聊两句",
            "课间：趴在桌上歇一会儿，看看窗外",
            "课间：去趟洗手间，回来伸个懒腰",
        )), "教学楼"
    if kind == clock.KIND_REST:
        if sid == "nap":
            if plan == clock.PLAN_TEACHING:
                return "午休：趴桌上睡一会儿，养养精神", "教室"
            return "在家午睡", "家"
        if sid == "wake":
            return ("起床洗漱，慢慢清醒过来", "家" if home else "宿舍")
        if sid == "wash":
            return ("在家洗漱", "家") if home else ("在宿舍洗漱", "宿舍")
        if sid == "before_sleep":
            return ("在家洗漱完准备睡觉", "家") if home else ("宿舍里洗漱完准备睡觉", "宿舍")
        if sid == "cleaning_daily":
            return "值日扫除：扫地擦黑板", "教室"
        return (name or "休息"), ("家" if home else "教室")
    # free
    if sid == "commute":
        return "背着书包走路去学校", "路上"
    if sid == "commute_home":
        return "放学回家，和同路同学聊着天", "回家路上"
    if sid == "return":
        return "返校路上，看看风景歇歇脚", "返校路上"
    if sid == "activity":
        return _pick(r, _JUNIOR_ACTIVITY_PAIRS)
    if sid == "after_school":
        return _pick(r, _JUNIOR_AFTERSCHOOL_PAIRS)
    if sid == "dorm":
        return "宿舍自由：和室友分零食、聊会儿天，歇一歇", "宿舍"
    if sid in ("evening_free",) or (sid == "free_evening" and not home):
        return _pick(r, (
            "晚自习前：和同桌在校园里吹吹风、聊两句",
            "晚自习前：在校园里走一走，活动下肩膀",
            "晚自习前：找个安静角落坐会儿，准备好书本",
        )), "校园"
    if sid == "home_evening" or (home and (sid in ("free_evening", "free_evening2") or sid.startswith("free_night"))):
        if difficulty == "hard" and not home:
            return _pick(r, _COLLEGE_DORM_DETAILS), "宿舍"
        return _pick(r, (
            "在家放松：看会儿电视，和家里人聊聊天",
            "在家：吃点水果、听听歌，慢慢歇下来",
            "在家：翻翻闲书，帮忙搭把手做点家务",
        )), "家"
    if home and sid in ("free_morning", "free_forenoon", "free_afternoon", "free_dusk"):
        return _pick(r, _JUNIOR_WEEKEND_PAIRS)
    if sid.startswith("free_night"):
        if home:
            return "在家：听听歌、发发呆，准备休息", "家"
        return "宿舍晚间自由：和室友卧谈、分享零食，渐渐安静下来", "宿舍"
    if home:
        return _pick(r, _JUNIOR_WEEKEND_PAIRS if plan == clock.PLAN_WEEKEND else (
            "在家放松：看会儿电视，和家里人聊聊天",
            "在家：吃点水果、听听歌，慢慢歇下来",
        ))
    if sid in ("free_afternoon", "free_dusk", "free_morning", "free_forenoon"):
        return _pick(r, _JUNIOR_WEEKEND_PAIRS)
    return _pick(r, _JUNIOR_AFTERSCHOOL_PAIRS)


def _campus_pair(state: Any, day: date, slot: Any, plan: str, difficulty: str,
                 kind: str, subject: Optional[str], stage: Optional[str] = None,
                 cfg: Any = None) -> Tuple[str, str]:
    actual = stage or _stage_of(state)
    if actual == "college":
        return _college_activity_pair(state, day, slot, plan, difficulty, kind, subject, cfg)
    return _junior_activity_pair(state, day, slot, plan, difficulty, kind, subject, cfg)



def _summary(state: Any, day: date, slot: Any, plan: str, difficulty: str,
             kind: str, subject: Optional[str], *, stage: Optional[str] = None,
             cfg: Any = None) -> str:
    """一句话说清「此刻在干什么」。食物与运动都给具体名字（身体要解析它们）。"""
    if (stage or _stage_of(state)) != "senior":
        return _campus_pair(state, day, slot, plan, difficulty, kind, subject, stage, cfg)[0]
    r = _rng_of(state, day, slot)
    sid = str(getattr(slot, "id", ""))
    name = str(getattr(slot, "name", "") or "")
    at_home = plan == clock.PLAN_WEEKEND

    if kind == clock.KIND_SLEEP:
        return "睡觉"

    if kind == clock.KIND_CLASS:
        if not subject:
            return name or "上课"
        if subject == "体育":
            return "体育课：%s" % _pick(r, _SPORTS)
        if subject in ("班会", "大扫除"):
            return subject
        return "%s课" % subject

    if kind == clock.KIND_MEAL:
        if meals_mod.cny_dinner_match(slot, day):
            feast = meals_mod.cny_feast_plan(state, slot, day=day)
            return "在家吃晚餐：%s" % feast["name"]
        meal = _meal_key(slot)
        dish = _pick(r, _MEAL_DISH[meal])
        where = "在家" if at_home else "食堂"
        return "%s吃%s：%s" % (where, _MEAL_LABEL[meal], dish)

    if kind == clock.KIND_STUDY:
        if sid == "morning_study":
            return "早读：背%s" % _pick(r, _READING)
        if sid == "evening_read":
            return "晚读：%s" % _pick(r, _STUDY_TASKS)
        return "%s：%s" % (name or "自习", _pick(r, _STUDY_TASKS))

    if kind == clock.KIND_BREAK:
        if sid == "break_big":
            return "大课间跑步：绕操场两圈"
        if sid == "morning_exercise":
            return "早操跑步"
        if sid in ("exercise", "activity"):
            return "大课间活动课：%s" % _pick(r, _SPORTS)
        if sid == "arrive":
            return "到校交作业"
        if sid == "prep":
            return "预备铃，准备上课"
        return "课间：%s" % _pick(r, _BREAK_DETAILS)

    if kind == clock.KIND_REST:
        if sid == "nap":
            return "在家午睡" if at_home else "午休：趴桌上睡一会儿"
        if sid == "cleaning_daily":
            return "值日扫除：扫地擦黑板"
        if sid == "wake":
            return "起床洗漱"
        if sid == "before_sleep":
            return "洗漱完准备睡"
        if sid == "wash":
            return "洗漱"
        return name or "休息"

    # free
    if sid == "after_school":
        return "放学后%s" % _pick(r, _SPORTS)
    if sid == "commute":
        return "走路去学校"
    if sid == "commute_home":
        return "放学回家"
    if sid == "return":
        return "返校路上"
    if sid == "evening_free":
        return "晚自习前：%s" % _pick(r, ("在教室待着", "去操场走一走", "和同桌闲聊"))
    if sid == "home_evening":
        return "在家：%s" % _pick(r, ("写作业", "看会儿电视", "帮家里做点事"))
    if sid == "dorm":
        return "宿舍卧谈"
    return "自由时间：%s" % _pick(r, _FREE_DETAILS)


def _location(state: Any, slot: Any, plan: str, difficulty: str,
              subject: Optional[str]) -> str:
    """她在哪儿。身体用它判断室内外（天气项只在室外生效）。"""
    sid = str(getattr(slot, "id", ""))
    # 走读回家、住宿回宿舍——判定只在 clock.is_boarding 一处，别在这另写一套。
    home = clock.home_place(difficulty)
    if plan == clock.PLAN_WEEKEND:
        return "家"
    if plan == clock.PLAN_WEEKEND_RETURN and sid not in _SCHOOL_SLOTS:
        return "家"
    by_id = {
        "sleep": home, "sleep_late": home, "wake": home,
        "morning_exercise": "操场", "arrive": "教室", "morning_study": "教室",
        "break_big": "操场", "exercise": "操场", "activity": "操场",
        "lunch": "食堂", "dinner": "食堂", "breakfast": "食堂",
        "nap": "教室", "prep": "教室", "after_school": "操场",
        "evening_read": "教室", "self_study": "教室", "study_1": "教室",
        "study_2": "教室", "evening_free": "教室", "cleaning_daily": "教室",
        "wash": home, "dorm": home, "before_sleep": home,
        "commute": "路上", "commute_home": "回家路上", "return": "返校路上",
        "home_evening": "家",
    }
    if sid in by_id:
        return by_id[sid]
    if sid.startswith("period_"):
        return "操场" if subject == "体育" else "教室"
    if sid.startswith("break_"):
        return "教室"
    if sid.startswith("free_"):
        return "家"
    kind = str(getattr(slot, "kind", ""))
    return {"class": "教室", "study": "教室", "meal": "食堂", "break": "教室",
            "sleep": home, "rest": home, "free": home}.get(kind, "教室")


#: 室外地点。身体只在室外才让天气项生效，所以这一位必须判准。
_OUTDOOR = frozenset({"操场", "路上", "回家路上", "返校路上", "校门口", "校外"})


def _is_indoor(location: str) -> bool:
    """她是不是在室内。认不出地点时按室内算（教室是默认场景）。"""
    return str(location or "") not in _OUTDOOR


def _describe(state: Any, day: date, slot: Any, plan: str, difficulty: str,
              cfg: Any = None) -> Dict[str, Any]:
    """(kind, summary, location)。current 与 next_plan 共用同一份翻译，
    免得「当前在数学课」和「下一步是数学课」两处口径走偏。"""
    raw_kind = str(getattr(slot, "kind", ""))
    kind = raw_kind if raw_kind in KINDS else _KIND_FALLBACK.get(raw_kind, "free")
    subject = _subject_of(state, day, slot)
    stage = _stage_of(state)
    if stage != "senior":
        summary, location = _campus_pair(state, day, slot, plan, difficulty, kind,
                                         subject, stage=stage, cfg=cfg)
    else:
        location = _location(state, slot, plan, difficulty, subject)
        summary = _summary(state, day, slot, plan, difficulty, kind, subject,
                           stage=stage, cfg=cfg)
    return {
        "kind": kind,
        "summary": summary,
        "location": location,
        # 身体认 current.indoor 这个布尔位：字符串 "室内" 它不认（会回 ok:false）。
        "indoor": _is_indoor(location),
    }


# ---------------------------------------------------------------- 睡眠

def _sleep_until(state: Any, moment: datetime, day: date, slot: Any,
                 cfg: Any = None) -> str:
    """睡着时「几点醒」，带时区的 ISO；不在睡就空串。

    必须整夜一起算：23:30 的 sleep_late 到 24:00 只是这一天的最后一段，
    真正的醒来时刻是第二天第一段非睡眠时段的结束点（06:50）。只报「24:00」
    会让身体半夜十二点把人叫醒。
    """
    if str(getattr(slot, "kind", "")) != clock.KIND_SLEEP:
        return ""
    end_day = day
    end_min = int(getattr(slot, "end_min", 0) or 0)
    cur_day = day
    cur_index = int(getattr(slot, "index", 0) or 0)
    for _ in range(64):  # 表异常时的死循环保险
        _, slots = _slots_of(state, cur_day, cfg)
        nxt = slots[cur_index + 1] if cur_index + 1 < len(slots) else None
        if nxt is None:
            cur_day = cur_day + timedelta(days=1)
            _, slots = _slots_of(state, cur_day, cfg)
            nxt = slots[0] if slots else None
            cur_index = 0
            if nxt is None or str(getattr(nxt, "kind", "")) != clock.KIND_SLEEP:
                break
            end_day, end_min = cur_day, int(getattr(nxt, "end_min", 0) or 0)
            continue
        if str(getattr(nxt, "kind", "")) != clock.KIND_SLEEP:
            break
        cur_index += 1
        end_day, end_min = cur_day, int(getattr(nxt, "end_min", 0) or 0)
    return _iso(_moment(end_day, end_min, moment))


# ---------------------------------------------------------------- 快照

def _blank(moment: datetime) -> Dict[str, Any]:
    return {
        "ready": False, "enabled": False,
        "date": moment.date().isoformat(), "queried_at": _iso(moment),
        "sleep_phase": "", "current": None, "next_plan": None, "sleep_until": "",
    }


def build_life_state(state: Any, now: Optional[datetime] = None,
                     cfg: Any = None, wake: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """get_life_state 的返回（字段与 麦麦身体-对外API.md 第三节逐条对齐）。

      ready       我们能不能给出可信信息（拿不到就 false，身体会保持上次的值）
      enabled     生活引擎是否开着（state.meta.enabled）
      date        快照针对哪一天
      queried_at  这次查询的时刻（身体拿它对齐钟点）
      sleep_phase 通常为空串（我们不知道睡眠分期）；仅在被消息吵醒的短时窗口里
                   返回 woken，让身体联动保持醒着，窗口结束就恢复原作息
      current     {kind, summary, location, start, end}；kind 只在这七个里
      next_plan   {kind, summary, start, end}（样例只要求 kind/summary/start，
                  多给 end 是给叙事层报「还有几分钟下课」用）
      sleep_until 睡着时的醒来时刻（ISO，带时区）；没睡或被吵醒就是空串

    全程不抛：这条路径被身体每 5 分钟调一次，异常只会变成宿主日志里的
    一行 traceback + 面板上的「取不到状态」。宁可 ready=false，也不炸。
    """
    moment = now or datetime.now()
    # 没有 meta 就不是世界状态（seed / 难度 / enabled 都在里面）。这种时候
    # 用默认值也能凑出一张作息表，但那等于替一个未初始化的世界编造生活 ——
    # 身体会照它算睡眠与活动，错误会被放大。所以直接报 ready=false。
    if state is None or getattr(state, "meta", None) is None:
        return _blank(moment)
    try:
        meta = state.meta
        enabled = bool(getattr(meta, "enabled", True))
        day = moment.date()
        plan, slots = _slots_of(state, day, cfg)
        slot = _slot_at(slots, moment)
        if slot is None:
            return dict(_blank(moment), enabled=enabled)
        difficulty = _difficulty(state)
        wake_info = wake if isinstance(wake, dict) and wake.get("active") else None
        if wake_info:
            # 被消息吵醒的窗口里，告诉身体“现在是醒着的”（woken 在身体侧映射到 0.0），
            # 这样身体联动不会在几分钟内把她又按回浅睡。
            wake_location = "家"
            stage = _stage_of(state)
            if stage == "college":
                wake_location = "宿舍"
            elif stage == "junior" and not _junior_is_home(slot, plan, difficulty):
                wake_location = "宿舍"
            current = {
                "kind": "rest",
                "summary": str(wake_info.get("phrase") or "刚被私聊消息吵醒，暂时醒着"),
                "location": wake_location,
            }
            current["start"] = str(wake_info.get("woke_at") or "")[-8:] or str(getattr(slot, "start", ""))
            current["end"] = str(wake_info.get("until") or "")[-8:] or str(getattr(slot, "end", ""))
            sleep_phase = "woken"
            sleep_until = ""
        else:
            current = _describe(state, day, slot, plan, difficulty, cfg)
            current["start"] = str(getattr(slot, "start", ""))
            current["end"] = str(getattr(slot, "end", ""))
            current = _align_meal_current(state, day, slot, current, moment=moment, slots=slots)
            sleep_phase = ""
            sleep_until = _sleep_until(state, moment, day, slot, cfg)

        return {
            "ready": True,
            "enabled": enabled,
            "date": day.isoformat(),
            "queried_at": _iso(moment),
            "sleep_phase": sleep_phase,
            "current": current,
            "next_plan": _next_plan(state, day, slot, cfg),
            "sleep_until": sleep_until,
        }
    except Exception:  # noqa: BLE001 - 轮询路径绝不把异常抛给宿主
        return _blank(moment)


#: 提前结算若贴着原饭段末尾完成，跨出 slot_end 后仍继续向身体报这顿 meal 的补偿窗口（秒）。
#: 窗口内 summary/start/end 与原饭段内完全一致，身体按去重键只触发一次。
_EARLY_COMPENSATE_SECONDS = 15 * 60.0


def _early_settled_ts(raw: Any) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(raw or "").strip()).timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


def _canteen_summary_for(state: Any, day_s: str, sid: str, settled_ts: Optional[float]) -> tuple:
    """从 recent 找这顿提前结算留下的真实菜名与场所，拼身体认得的 summary。"""
    best = None
    best_diff = None
    for row in reversed(list(getattr(state, "recent", None) or [])):
        if not isinstance(row, dict) or str(row.get("at") or "")[:10] != day_s:
            continue
        meta = row.get("meta")
        if not isinstance(meta, dict) or not isinstance(meta.get("canteen"), dict):
            continue
        row_slot = str(row.get("slot") or "")
        meta_sid = str(meta.get("slot_id") or meta["canteen"].get("slot_id") or "")
        if row_slot == sid or meta_sid == sid:
            best = row
            break
        if settled_ts is not None:
            try:
                ev_ts = datetime.fromisoformat(str(row.get("at"))).timestamp()
            except (ValueError, TypeError, OverflowError):
                continue
            diff = abs(ev_ts - settled_ts)
            if diff <= 1200 and (best_diff is None or diff < best_diff):
                best, best_diff = row, diff
    if not best:
        return None, ""
    canteen = best["meta"]["canteen"]
    dish = str(canteen.get("dish") or best["meta"].get("menu") or "").strip()
    if not dish:
        return None, ""
    label = _MEAL_LABEL.get(sid, "这一顿")
    venue = str(canteen.get("venue") or best["meta"].get("venue") or "").strip()
    if venue == "家":
        summary = "在家吃%s：%s" % (label, dish)
    elif venue == "食堂":
        summary = "在食堂吃%s：%s" % (label, dish)
    else:
        summary = "在校外小店吃%s：%s" % (label, dish)
    return summary, dish


def _align_meal_current(state: Any, day: date, slot: Any, current: Dict[str, Any],
                        *, moment: Optional[datetime] = None, slots: Any = None) -> Dict[str, Any]:
    """外食商量过的那一顿：商量期间不提前报 meal（免得身体先按随机假菜吃一遍）；
    提前结算完成后，在原饭段内以及紧贴饭段末尾的补偿窗口内，把 current 对齐到真实菜名
    （summary 与 start/end 恒定，身体去重键不变、只触发一次，且跨 slot_end 轮询也不漏吃）。
    普通没商量的餐完全走原 _describe 逻辑。
    """
    evo = getattr(state, "evolution", None)
    if not isinstance(evo, dict):
        return current
    day_s = day.isoformat()
    sid = str(getattr(slot, "id", "") or "")
    box = evo.get("meal_dialogue")
    pend = box.get("pending") if isinstance(box, dict) else None
    if (str(getattr(slot, "kind", "") or "") == clock.KIND_MEAL and isinstance(pend, dict)
            and str(pend.get("slot_id") or "") == sid and str(pend.get("day") or "") == day_s):
        out = dict(current)
        out["kind"] = "break"
        out["summary"] = "正在商量这一顿的安排"
        return out

    early = evo.get("early_meal_slots")
    if not isinstance(early, dict):
        return current
    slot_kind = str(getattr(slot, "kind", "") or "")
    cur_key = "%s|%s" % (day_s, sid)
    chosen_sid = ""
    settled_ts = None
    if slot_kind == clock.KIND_MEAL and cur_key in early:
        # 还在原饭段内：只要是自己这顿的 early，就稳定报 meal 到饭段结束
        chosen_sid = sid
        settled_ts = _early_settled_ts(early.get(cur_key))
    elif slot_kind != clock.KIND_MEAL and moment is not None:
        # 刚跨出原饭段（比如贴着 slot_end 才结算完）：在补偿窗口内补报，且不覆盖任何正常 meal
        now_ts = moment.timestamp()
        best_ts = None
        for k, raw_ts in early.items():
            k_s = str(k)
            if not k_s.startswith(day_s + "|"):
                continue
            ts = _early_settled_ts(raw_ts)
            if ts is None or not (-60.0 <= now_ts - ts <= _EARLY_COMPENSATE_SECONDS):
                continue
            if best_ts is None or ts > best_ts:
                best_ts, chosen_sid = ts, k_s.split("|", 1)[1]
                settled_ts = ts
        if not chosen_sid:
            return current
    else:
        # 当前是另一顿正常 meal，绝不拿旧 early 盖它
        return current

    summary, _dish = _canteen_summary_for(state, day_s, chosen_sid, settled_ts)
    if not summary:
        return current
    out = dict(current)
    out["kind"] = "meal"
    out["summary"] = summary
    # start/end 固定用被结算那顿原 slot 的值，保证跨 slot 前后去重键不变
    for s in list(slots or []):
        if str(getattr(s, "id", "") or "") == chosen_sid:
            st_s = str(getattr(s, "start", "") or "")
            en_s = str(getattr(s, "end", "") or "")
            if st_s and en_s:
                out["start"], out["end"] = st_s, en_s
            break
    return out


def _next_plan(state: Any, day: date, slot: Any, cfg: Any = None) -> Optional[Dict[str, Any]]:
    """下一段安排。走到当天最后一段就看第二天的第一段（通常是睡觉）。"""
    _, slots = _slots_of(state, day, cfg)
    index = int(getattr(slot, "index", 0) or 0)
    if index + 1 < len(slots):
        nxt, nxt_day = slots[index + 1], day
    else:
        nxt_day = day + timedelta(days=1)
        _, nxt_slots = _slots_of(state, nxt_day, cfg)
        if not nxt_slots:
            return None
        nxt = nxt_slots[0]
    plan, _ = _slots_of(state, nxt_day, cfg)
    described = _describe(state, nxt_day, nxt, plan, _difficulty(state), cfg)
    return {
        "kind": described["kind"],
        "summary": described["summary"],
        "start": str(getattr(nxt, "start", "")),
        "end": str(getattr(nxt, "end", "")),
    }


__all__ = ["KINDS", "build_life_state"]
