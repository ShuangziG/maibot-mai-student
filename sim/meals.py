# -*- coding: utf-8 -*-
"""一餐饭的选择、花销以及这顿饭本身做得怎么样。

`plan_meal()` 是纯规划：读世界状态里的学段和余额，抽菜单、场所、品质与说法；
不扣钱、不改 needs、不写事件。扣款和生理结算留在 physiology，调用方拿到
`price` 后自行记账。这样同一个随机流可以重放，也方便直接检查一份饭的来由。

学段取 `state.career.stage` / `state.stage`，再兼容演化层 `evolution['student_stage']` 与 `state.meta.stage`；
旧存档没有这个字段，或字段认不出来时按高中（senior）处理。内部值用
junior / senior / college（兼容 university），同时接受初高中、大学等常见写法。

品质和余额是两条线：余额决定去哪个窗口、点多少钱的东西；品质只由这一顿
本身决定。食堂做得重油、面煮坨或鱼片发腥，再贵的一顿也会难吃；不合个人
口味不算质量缺陷。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:  # 宿主按包加载；单测把插件根放在 sys.path 时走下面的绝对导入
    from ..core.rng import choice, weighted
except ImportError:  # pragma: no cover - 单测/冒烟以插件目录为根
    from core.rng import choice, weighted


@dataclass(frozen=True)
class _Dish:
    name: str
    price: float
    category: str
    flaw: str  # 真做坏了才拿出来；不是“有人不爱吃”


RESERVE = 5.0
# 走读生在家用午晚餐时，即使吃得起小店也不是顿顿都往外跑；多数在家，偶尔换口味。
_SECONDARY_HOME_OUTING_CHANCE = 0.38
# 老版本 meal 键给早餐写作“其他”，存档和身体回写都沿用过，保留原口径；
# label 才是人话，text 直接用饭菜名和场所，不再套旧版“早餐是xx，还行”。
_STD_BASE = {"其他": 7.0, "午餐": 14.0, "晚餐": 13.0}
_UNI_COMFORT = {"其他": 9.0, "午餐": 15.0, "晚餐": 14.0}

# ---------------------------------------------------------------- 初高中：校内食堂

_CAMPUS_BREAKFAST: Tuple[_Dish, ...] = (
    _Dish("包子配豆浆", 5.5, "食堂早餐", "包子没蒸透，面皮发黏，里面还是温吞的"),
    _Dish("馒头、咸菜和小米粥", 4.0, "食堂早餐", "小米粥熬糊了，带着一股焦苦味"),
    _Dish("鸡蛋饼配豆浆", 6.0, "食堂早餐", "鸡蛋饼煎过了火，边缘发焦发苦"),
    _Dish("肉包子配小米粥", 6.5, "食堂早餐", "肉馅有点腥，油也放得重"),
    _Dish("青菜肉丝面", 8.0, "食堂早餐", "面条煮坨了，汤也放咸了"),
    _Dish("葱油花卷配豆浆", 5.0, "食堂早餐", "花卷是凉的，面发硬，葱油还有股焦味"),
)

_CAMPUS_LUNCH: Tuple[_Dish, ...] = (
    _Dish("番茄炒蛋盖饭", 11.0, "食堂套餐", "盐放重了，番茄汤汁拌着饭都发咸"),
    _Dish("青椒肉丝盖饭", 13.0, "食堂套餐", "肉丝炒得太老，嚼起来发柴"),
    _Dish("香菇滑鸡饭", 14.0, "食堂套餐", "油放多了，鸡肉和香菇底下汪着一层油"),
    _Dish("红烧鸡腿饭", 14.0, "食堂套餐", "鸡腿炖过了火，肉发柴，汤汁还齁咸"),
    _Dish("麻婆豆腐盖饭", 10.0, "食堂套餐", "勾芡结成一块一块的，调味又咸又重"),
    _Dish("土豆牛腩饭", 16.0, "食堂套餐", "牛腩没炖烂，嚼着费劲，汤也偏油"),
    _Dish("肉末茄子盖饭", 11.0, "食堂套餐", "茄子吸了太多油，吃到底下腻得慌"),
    _Dish("西兰花炒肉片配米饭", 13.0, "食堂套餐", "西兰花炒过头，发黄发软，盐也没炒匀"),
    _Dish("蛋炒饭配紫菜汤", 9.5, "食堂套餐", "蛋炒饭用油太多，米粒黏成小团"),
    _Dish("鱼香肉丝盖饭", 14.0, "食堂套餐", "鱼香汁下得太重，又咸又腻"),
)

_CAMPUS_DINNER: Tuple[_Dish, ...] = (
    _Dish("红烧肉配米饭", 16.0, "食堂现炒", "烧过了火，肥肉发腻，瘦肉又干又柴"),
    _Dish("青椒土豆丝配米饭", 9.0, "食堂现炒", "土豆丝炒得软塌塌的，盐还放重了"),
    _Dish("西红柿鸡蛋面", 10.0, "食堂面档", "面汤太咸，面条也泡坨了"),
    _Dish("猪肉白菜水饺", 12.0, "食堂面档", "饺子皮煮破了好几颗，馅里带着腥气"),
    _Dish("炒河粉", 13.0, "食堂现炒", "河粉炒得过油，盘底积了一层油"),
    _Dish("卤肉饭", 14.0, "食堂套餐", "卤汁太咸，肉也卤老了，嚼着发干"),
    _Dish("酸辣粉", 10.0, "食堂面档", "汤底咸得发苦，粉条泡久了，筷子一夹就断"),
    _Dish("冬瓜排骨汤配米饭", 15.0, "食堂套餐", "汤面浮着一层冷油，冬瓜炖得太烂"),
    _Dish("木须肉配米饭", 13.0, "食堂现炒", "鸡蛋和木耳炒老了，油重发腻"),
)

_CAMPUS_BUDGET: Dict[str, Tuple[_Dish, ...]] = {
    "其他": (
        _Dish("馒头、咸菜和白粥", 3.5, "食堂特价早餐", "馒头凉了发硬，白粥有股焦味"),
        _Dish("素包子配白粥", 4.0, "食堂特价早餐", "素包子皮发黏，馅里的青菜已经发黄"),
        _Dish("清汤面配咸菜", 4.5, "食堂特价早餐", "汤只有死咸，面条煮得软烂"),
    ),
    "午餐": (
        _Dish("土豆丝盖饭", 4.5, "食堂特价窗口", "大锅土豆丝炒得发黑，咸得发苦"),
        _Dish("白菜豆腐盖饭", 5.0, "食堂特价窗口", "白菜炖得发黄发烂，油水却不少"),
        _Dish("米饭配炒青菜", 4.5, "食堂特价窗口", "青菜炒过了头，发黄发软，盐也没化开"),
        _Dish("馒头配大锅菜", 4.0, "食堂特价窗口", "馒头凉透了发硬，大锅菜咸得发苦"),
        _Dish("青菜清汤面", 5.5, "食堂特价窗口", "面汤除了咸没别的味，面条还坨了"),
    ),
    "晚餐": (
        _Dish("番茄素面", 5.5, "食堂特价窗口", "番茄卤熬糊了，带一股焦苦味"),
        _Dish("米饭配两份素菜", 5.0, "食堂特价窗口", "大锅豆腐烧碎了，菜汤又咸又油"),
        _Dish("土豆丝盖饭", 4.5, "食堂特价窗口", "大锅土豆丝炒得发黑，咸得发苦"),
        _Dish("馒头、咸菜和白粥", 3.5, "食堂特价窗口", "馒头凉了发硬，白粥有股焦味"),
        _Dish("青菜清汤面", 5.5, "食堂特价窗口", "面汤除了咸没别的味，面条还坨了"),
    ),
}

# ---------------------------------------------------------------- 初高中：家中与校外

_HOME_BREAKFAST: Tuple[_Dish, ...] = (
    _Dish("小米粥、鸡蛋和咸菜", 3.5, "家常早餐", "小米粥熬糊了，带着焦苦味"),
    _Dish("包子配豆浆", 5.0, "家常早餐", "包子没蒸透，面皮发黏"),
    _Dish("西红柿鸡蛋面", 5.5, "家常早餐", "面条煮坨了，面汤也偏咸"),
    _Dish("馒头配煎蛋和咸菜", 4.5, "家常早餐", "煎蛋边缘煎糊了，带着焦苦味"),
    _Dish("豆浆油条", 4.0, "家常早餐", "油条放久了，软塌塌的，还有股回锅油的哈喇味"),
    _Dish("青菜肉丝粥", 4.8, "家常早餐", "肉丝有点腥，粥也调咸了"),
    _Dish("葱油拌面", 5.0, "家常早餐", "葱油熬焦发苦，面条黏成一团"),
)

_HOME_BUDGET_BREAKFAST: Tuple[_Dish, ...] = (
    _Dish("白粥配咸菜", 2.0, "家常早餐", "粥底糊了，带着焦苦味"),
    _Dish("馒头配热水", 2.5, "家常早餐", "馒头是凉的，面心发硬，只能泡着吃"),
    _Dish("挂面卧鸡蛋", 3.5, "家常早餐", "挂面煮烂了，汤也放咸了"),
    _Dish("稀饭配煎馒头片", 3.0, "家常早餐", "馒头片煎糊了，边缘发黑发苦"),
)

_HOME_REGULAR: Tuple[_Dish, ...] = (
    _Dish("西红柿炒蛋配米饭", 7.5, "家常菜", "盐没炒匀，一口淡一口咸，鸡蛋也炒老了"),
    _Dish("青椒肉丝配米饭", 9.0, "家常菜", "肉丝炒老了，嚼着发柴"),
    _Dish("土豆炖牛肉配米饭", 11.0, "家常菜", "牛肉没炖烂，有些发硬，汤汁又偏咸"),
    _Dish("红烧鸡腿配米饭", 10.0, "家常菜", "鸡腿烧过了火，肉发柴，酱汁发咸"),
    _Dish("肉末茄子配米饭", 8.5, "家常菜", "茄子油焖过头，软烂发腻"),
    _Dish("白菜猪肉水饺", 8.0, "家常菜", "水饺煮破了皮，馅里有一股腥味"),
    _Dish("香菇青菜面", 7.5, "家常菜", "香菇卤太咸，面条也煮软了"),
    _Dish("红烧鱼块配米饭", 11.5, "家常菜", "鱼块带着腥味，煎得又老又干"),
    _Dish("家常豆腐配米饭", 7.5, "家常菜", "豆腐煎碎了，酱油放重，发咸发苦"),
    _Dish("酸辣土豆丝配米饭", 7.0, "家常菜", "土豆丝炒得发黏，盐下重了，越吃越渴"),
    _Dish("蛋炒饭配紫菜蛋花汤", 7.0, "家常菜", "炒饭油放多了，米粒结成团"),
    _Dish("芹菜炒肉配米饭", 8.5, "家常菜", "芹菜炒老了，肉片发柴"),
)

_HOME_BUDGET: Tuple[_Dish, ...] = (
    _Dish("西红柿鸡蛋面", 4.0, "家常便饭", "面煮坨了，汤也放咸了"),
    _Dish("青菜蛋炒饭", 4.5, "家常便饭", "油放多了，饭粒黏成团"),
    _Dish("土豆丝盖饭", 4.0, "家常便饭", "土豆丝糊了边，盐还没炒匀"),
    _Dish("白菜豆腐汤配米饭", 4.5, "家常便饭", "白菜炖黄了，豆腐汤又咸又油"),
    _Dish("酱油挂面配青菜", 3.0, "家常便饭", "面软烂成一团，汤底只有死咸"),
)

_OUTSIDE: Tuple[_Dish, ...] = (
    _Dish("兰州牛肉面", 15.0, "面馆", "牛肉汤放咸了，面条泡软了，没一点筋道"),
    _Dish("黄焖鸡配米饭", 19.0, "小馆", "鸡块炖老了，酱汁又咸又油"),
    _Dish("沙县蒸饺配拌面", 14.0, "小吃店", "拌面坨成一团，花生酱发腻，蒸饺皮也干硬"),
    _Dish("麻辣烫", 18.0, "小吃店", "汤底盐放重了，宽粉煮烂了，丸子还有点腥"),
    _Dish("砂锅米线", 16.0, "米线店", "砂锅底烧糊了，整锅汤带着焦苦味"),
    _Dish("小炒肉盖饭", 21.0, "小炒店", "肉煸得太干发硬，酱油又放重了"),
    _Dish("酸菜鱼米线", 23.0, "米线店", "鱼片煮老了，还带着土腥味，汤咸得发苦"),
    _Dish("牛肉粉丝汤配烧饼", 16.0, "小吃店", "汤放咸了，烧饼是凉的，硬得掉渣"),
    _Dish("鱼香茄子盖饭", 15.0, "小馆", "茄子油重，酱汁又咸又腻"),
    _Dish("猪肉大葱水饺", 17.0, "饺子馆", "饺子皮煮破了，肉馅发干，还有点腥"),
    _Dish("回锅肉盖饭", 20.0, "小炒店", "肉片炒得又干又硬，豆瓣酱放重了，咸得发苦"),
    _Dish("街口麻辣香锅", 24.0, "香锅店", "油放得太多，底下的菜全泡在油里，还偏咸"),
)

# ---------------------------------------------------------------- 大学：多档位食堂

_UNI_BASIC = "基础保障窗口"
_UNI_SELF = "自选窗口"
_UNI_SPECIAL = "特色现做窗口"
_UNI_STIRFRY = "小炒窗口"
_UNI_REGIONAL = "地方风味窗口"

_UNI_BREAKFAST: Tuple[_Dish, ...] = (
    _Dish("豆浆油条", 4.5, _UNI_BASIC, "油条放久了，软塌塌的，还有股回锅油的哈喇味"),
    _Dish("小米粥、鸡蛋和馒头", 5.0, _UNI_BASIC, "小米粥熬糊了，带着一股焦苦味"),
    _Dish("肉包子配豆浆", 5.5, _UNI_BASIC, "肉馅有点腥，面皮也发黏"),
    _Dish("白粥配咸菜和花卷", 4.0, _UNI_BASIC, "花卷凉了发硬，白粥有股焦味"),
    _Dish("杂粮煎饼", 7.0, _UNI_SELF, "煎饼摊得太厚，里面发黏，薄脆也受潮了"),
    _Dish("小笼包配豆腐脑", 9.0, _UNI_SELF, "小笼包皮没蒸透，底下一层黏面，豆腐脑还偏咸"),
    _Dish("皮蛋瘦肉粥配油条", 8.0, _UNI_SELF, "粥熬糊了，瘦肉发柴，油条也回软了"),
    _Dish("鸡蛋灌饼配豆浆", 7.5, _UNI_SELF, "饼煎得发干发硬，里面油太多"),
    _Dish("兰州牛肉面", 11.0, _UNI_REGIONAL, "汤太咸，面坨了，牛肉片干得嚼不动"),
    _Dish("武汉热干面", 10.0, _UNI_REGIONAL, "面放久了发干结成团，芝麻酱油得发腻，盐也重"),
    _Dish("鲜虾肠粉", 11.0, _UNI_REGIONAL, "肠粉皮蒸老了发硬，虾仁有点腥，豉油还死咸"),
    _Dish("牛肉粉丝汤配烧饼", 12.0, _UNI_REGIONAL, "汤放咸了，粉丝泡烂了，烧饼也凉硬了"),
)

_UNI_MAIN: Tuple[_Dish, ...] = (
    # 便宜也能吃饱，但便宜不等于一定难吃；品质另外抽。
    _Dish("一荤一素米饭套餐", 8.0, _UNI_BASIC, "大锅菜油盐都重，青菜焖得发黄，肉也炒老了"),
    _Dish("两素一饭", 6.5, _UNI_BASIC, "豆腐烧碎了，菜汤咸得发苦，白菜也炖烂了"),
    _Dish("番茄鸡蛋面", 7.5, _UNI_BASIC, "番茄卤熬糊了，带着焦苦味，面条也坨了"),
    _Dish("香菇鸡肉盖饭", 9.5, _UNI_BASIC, "鸡肉炒得发柴，香菇吸了过多的油"),
    _Dish("猪肉白菜水饺", 9.0, _UNI_BASIC, "水饺煮破了皮，肉馅发腥，汤也偏咸"),
    _Dish("香菇滑鸡木桶饭", 12.0, _UNI_SELF, "酱汁太咸，鸡肉发柴，下面的米饭被泡得太软"),
    _Dish("咖喱鸡排饭", 13.0, _UNI_SELF, "鸡排炸过了火，外皮发硬，咖喱也偏咸发苦"),
    _Dish("鱼香肉丝盖饭", 11.0, _UNI_SELF, "鱼香汁放得太重，又咸又腻，木耳也炒老了"),
    _Dish("青椒牛柳盖饭", 15.0, _UNI_SELF, "牛柳炒老了，嚼着发韧，油也重"),
    _Dish("卤鸡腿配时蔬米饭", 12.5, _UNI_SELF, "鸡腿卤得太久，肉发柴，卤汁还发苦"),
    _Dish("蛋包饭配蔬菜", 13.0, _UNI_SELF, "蛋皮煎老了，边上一圈发焦发干，炒饭又太油"),
    _Dish("麻辣烫", 15.0, _UNI_SPECIAL, "汤底盐和味精放重了，越吃越口渴，宽粉也煮烂了"),
    _Dish("砂锅米线", 14.0, _UNI_SPECIAL, "砂锅底烧糊了，整锅汤带着焦苦味"),
    _Dish("砂锅豆腐", 12.5, _UNI_SPECIAL, "豆腐炖碎了，汤又咸又油，粉丝泡得太烂"),
    _Dish("水煮肉片", 20.0, _UNI_SPECIAL, "炝油倒得太重，肉片发柴，底下积了厚厚一层油，盐也重"),
    _Dish("酸菜鱼", 22.0, _UNI_SPECIAL, "鱼片煮老了，汤底咸得发苦，有几片还带着土腥味"),
    _Dish("番茄肥牛锅", 18.0, _UNI_SPECIAL, "番茄汤底熬糊发苦，肥牛煮老了，油也偏重"),
    _Dish("小炒黄牛肉", 24.0, _UNI_STIRFRY, "牛肉炒得太老，辣椒也炒糊了，咸得发苦"),
    _Dish("小炒肉配米饭", 18.0, _UNI_STIRFRY, "五花肉煸得发干发硬，酱油放重了，油还多"),
    _Dish("小炒香干回锅肉", 16.0, _UNI_STIRFRY, "回锅肉炒得干硬，香干也发硬，豆瓣酱放重发咸"),
    _Dish("兰州牛肉面", 13.0, _UNI_REGIONAL, "牛肉汤放咸了，面条煮过头，没一点筋道"),
    _Dish("陕西油泼面", 11.0, _UNI_REGIONAL, "面坨成一团，辣油泼糊了发苦，盐也没拌匀"),
    _Dish("广式烧腊双拼饭", 16.0, _UNI_REGIONAL, "烧鸭皮凉了发韧，卤汁又咸又腻"),
    _Dish("螺蛳粉", 12.0, _UNI_REGIONAL, "米粉煮过头，酸汤咸得发苦，花生也受潮不脆"),
    _Dish("云南过桥米线", 15.0, _UNI_REGIONAL, "鸡汤浮着一层冷油，米线泡得软烂，汤还偏咸"),
    _Dish("肉夹馍配凉皮", 12.5, _UNI_REGIONAL, "馍凉了发硬，凉皮调料水太咸，面筋也发酸"),
)

_UNI_MENUS: Dict[str, Tuple[_Dish, ...]] = {
    "其他": _UNI_BREAKFAST,
    "早餐": _UNI_BREAKFAST,
    "午餐": _UNI_MAIN,
    "晚餐": _UNI_MAIN,
}

_ALL_DISHES: Tuple[_Dish, ...] = (
    _CAMPUS_BREAKFAST + _CAMPUS_LUNCH + _CAMPUS_DINNER
    + sum(_CAMPUS_BUDGET.values(), ()) + _HOME_BREAKFAST + _HOME_BUDGET_BREAKFAST
    + _HOME_REGULAR + _HOME_BUDGET + _OUTSIDE + _UNI_BREAKFAST + _UNI_MAIN
)

_STAGE_ALIASES = {
    "junior": "junior", "middle": "junior", "middleschool": "junior",
    "初中": "junior", "中学生": "junior",
    "senior": "senior", "high": "senior", "highschool": "senior", "old": "senior",
    "高中": "senior", "中学": "senior",
    "university": "college", "college": "college", "undergraduate": "college",
    "大学": "college", "本科": "college",
}


def _stage_of(state: Any) -> str:
    """旧 WorldState 没有 stage，默认高中；新存档用 career.stage。"""
    candidates: List[Any] = []
    # 新会话优先看生涯/世界主状态；主状态尚未同步时再读演化层里的学段记录。
    for holder in (getattr(state, "career", None), state):
        if holder is not None:
            candidates.append(getattr(holder, "stage", None))
    evolution = getattr(state, "evolution", None)
    if isinstance(evolution, dict):
        record = evolution.get("student_stage")
        if isinstance(record, dict):
            candidates.append(record.get("stage"))
        else:
            candidates.append(record)
    meta = getattr(state, "meta", None)
    if meta is not None:
        candidates.append(getattr(meta, "stage", None))
    for value in candidates:
        if value is None:
            continue
        value = getattr(value, "value", value)
        key = str(value).strip().lower().replace("_", "").replace("-", "").replace(" ", "")
        if key in _STAGE_ALIASES:
            return _STAGE_ALIASES[key]
    return "senior"


def _meal_of(slot: Any) -> Tuple[str, str]:
    """返回（旧 meta.meal 口径, 人话标签）。"""
    name = str(getattr(slot, "name", "") or "")
    if "早" in name:
        return "其他", "早饭"
    if "午" in name:
        return "午餐", "午餐"
    if "晚" in name:
        return "晚餐", "晚餐"
    return "其他", "这一顿"


def _money_of(state: Any) -> float:
    needs = getattr(state, "needs", None)
    try:
        return max(0.0, float(getattr(needs, "money", 0.0) or 0.0))
    except (TypeError, ValueError):
        return 0.0


def _quality_of(r: Any) -> float:
    """品质与余额、学段、菜品独立；大部分时候能吃，偶尔碰上真做坏的。"""
    roll = r.random()
    if roll < 0.12:
        quality = r.uniform(0.16, 0.375)
    elif roll < 0.42:
        quality = r.uniform(0.38, 0.655)
    else:
        quality = r.uniform(0.66, 0.97)
    return round(quality, 3)


def _taste_of(quality: float) -> str:
    if quality >= 0.66:
        return "好吃"
    if quality >= 0.38:
        return "还行"
    return "难吃"


# 口感只说来这一顿实际吃到的感受。三个场所各用各的话：校外小店的烟火气、
# 食堂的日常手艺、家里的家常温度，不互相串场，也不拿夸张形容词硬夸。
_GOOD_CANTEEN_NOTES = (
    "窗口刚打出来，还冒着热气，咸淡正合适，吃着挺舒坦。",
    "今天这份做得入味，火候也刚好，吃着比看着还香。",
    "热菜热饭地下肚，味道正，分量也够，吃完很满足。",
    "这次没糊弄，菜热、味匀，平常的一顿也吃得挺顺口。",
    "吃着顺口，油也没放重，不声不响就吃掉了大半份。",
    "没什么花哨的，就是热乎、对味，吃完胃里很踏实。",
    "今天师傅的火候拿捏得好，一口一口慢慢吃完，挺舒服。",
)
_GOOD_HOME_NOTES = (
    "刚出锅就端上桌，热气还在，家常调味不重，吃着舒坦。",
    "家里这顿做得用心，咸淡正好，简单但吃得很香。",
    "热热乎乎的一碗下肚，味道顺口，胃里也暖了。",
    "火候和调味都刚好，平常的饭菜也能吃得很满足。",
    "不花哨，胜在新鲜热乎、合口，慢慢吃完胃里很踏实。",
    "这顿做得格外顺口，不齁不腻，家常饭吃着就是安心。",
)
_OK_HOME_NOTES = (
    "味道中规中矩，就是平常家里的味道，吃饱没问题。",
    "不算多出彩，也没什么毛病，热热乎乎吃完了。",
    "盐放得普通，火候也普通，就是一顿家常饭。",
    "吃着还行，不惊艳，吃完胃里挺踏实。",
    "家常做法，调味不重也不淡，没什么好挑的，踏实吃饱了。",
)
_OK_CANTEEN_NOTES = (
    "窗口打来的，味道中规中矩，热热乎乎能吃饱。",
    "不算多惊艳，也没什么毛病，就是平常的一顿。",
    "调味普普通通，分量够填饱肚子，吃完就去忙别的了。",
    "吃着还行，没留下什么印象，反正肚子是饱了。",
    "食堂日常水平，刚打出来还温热，管饱，谈不上多享受。",
    "盐没放重，菜也没凉，今天这份就是踏踏实实的一顿食堂饭。",
    "大锅菜的调味匀不到每片菜上，不过整体还能接受，配着热饭吃完了。",
)
# 校外小店的好吃反应跟着具体那碗菜走，避免给每个馆子都套同一句夸词。
_OUTSIDE_GOOD_NOTES: Dict[str, Tuple[str, ...]] = {
    "兰州牛肉面": (
        "面端上来还烫嘴，汤鲜，面条也有嚼劲，连汤都多喝了几口。",
        "热腾腾一碗，辣子香但不冲，慢慢吃到最后身上都暖和了。",
    ),
    "黄焖鸡配米饭": (
        "鸡块炖得入味，汤汁拌米饭正好，最后连碗边的汁都拌干净了。",
        "砂锅一直热着，鸡肉不柴，配菜也炖得软，配着米饭吃得很踏实。",
    ),
    "沙县蒸饺配拌面": (
        "拌面刚端来还热着，花生酱裹得很匀，配着蒸饺一口接一口。",
        "面香酱足但不腻，蒸饺刚好一口一个，两样吃下来很饱。",
    ),
    "麻辣烫": (
        "自己挑的菜煮得刚好，汤底香而不燥，慢慢吃完浑身都暖了。",
        "碗里热气扑脸，粉和菜都入了味，连喝了几口汤才舍得放筷子。",
    ),
    "砂锅米线": (
        "砂锅端上桌还在冒泡，汤热粉滑，吹一吹慢慢吃到了底。",
        "汤底鲜热，不油不腻，米线吸饱了汤，吃完很舒坦。",
    ),
    "小炒肉盖饭": (
        "小炒是现出锅的，肉香带着锅气，青椒还脆，拌进饭里没一会儿就吃完了。",
        "肉片有肥有瘦，煸得香而不干，酱汁刚好够拌一碗饭，吃得很过瘾。",
    ),
    "酸菜鱼米线": (
        "鱼片嫩，酸菜爽口，汤酸得开胃，最后米线捞得干干净净。",
        "热汤酸香但不冲，鱼肉嫩滑，配着爽脆的酸菜很开胃，吃到身上微热。",
    ),
    "牛肉粉丝汤配烧饼": (
        "汤烫嘴，烧饼外皮还酥，掰开泡一半、干吃一半，热乎乎的很顶饱。",
        "汤鲜味足，粉丝吸饱了汤，烧饼掰碎了泡着吃，最后一点没剩。",
    ),
    "鱼香茄子盖饭": (
        "茄子烧得软而入味，酱汁不腻，拌着米饭吃很顺口。",
        "茄子过了油却不腻，鱼香汁酸甜刚好，家常又下饭，吃完很满足。",
    ),
    "猪肉大葱水饺": (
        "饺子捞出来还冒着热气，皮薄馅足，蘸一点醋，一口一个正好。",
        "咬开有汁，肉馅鲜香，葱味不冲，热热乎乎一盘下肚很踏实。",
    ),
    "回锅肉盖饭": (
        "肉片煸得香，配菜也脆，酱香足但没压住肉味，配米饭很下饭。",
        "酱香一出来就知道火候对了，肉不腻、配菜也入味，米饭拌着汁吃得很香。",
    ),
    "街口麻辣香锅": (
        "料炒得干香，藕片还脆着，辣度也刚好，一边吃一边挑，没一会儿见了底。",
        "端上来一大盆，红油亮却不腻口，每样菜都裹上了味，吃得过瘾又不觉得撑。",
    ),
}
# 将来加了没单独写好吃反应的菜，也只夸小店这顿做得实在，不借用其他场所的说法。
_OUTSIDE_GOOD_GENERAL = (
    "现做现端上来，热乎、对味，这一顿吃得很舒坦。",
    "味道做得实在，不油不淡，吃完胃里挺满足。",
    "小店这顿没踩雷，热热乎乎吃得很香，下次路过还想来。",
)
# 小店普通水平的一餐：可能普通、可能只是图个热乎，但不抢食堂的词。
_OUTSIDE_OK_NOTES = (
    "小店做的，味道不算多惊艳，热热乎乎吃饱了。",
    "端上来还烫，调味普普通通，胜在现做现吃。",
    "没吃出什么特别，也不算踩雷，填饱肚子刚好。",
    "就是平时出来换口味会吃的一顿，谈不上惊喜，吃完挺踏实。",
    "分量倒是实在，味道中规中矩，慢慢吃完也没觉得腻。",
    "手艺谈不上多出彩，偶尔在外面吃一次，清静又自在。",
    "口味很家常，没有哪一口特别惊艳，热乎吃饱也就知足了。",
)
_BAD_ENDINGS = (
    "最后剩了小半份，实在不想再动筷子。",
    "勉强垫了两口，这一顿吃得有点糟心。",
    "硬着头皮吃了些，剩下的还是没吃完。",
    "吃了几口就搁下筷子了，嘴里还难受。",
)
_OUTSIDE_BAD_ENDINGS = (
    "剩下小半份没再动，本来是想出来换换口味的。",
    "勉强吃了些，最后搁下筷子，这顿吃得实在不舒坦。",
    "吃了几口就停下来了，出来一趟吃得有点郁闷。",
    "硬着头皮咽了些，剩下的还是没吃完，下次不太想来了。",
)


def _venue_prefix(venue: str, name: str) -> str:
    if venue == "家":
        return "在家里吃了%s，" % name
    if venue == "校外小店":
        return "去校外小店吃了%s，" % name
    return "在学校食堂要了一份%s，" % name


def _compose_text(venue: str, name: str, taste: str, defect: Optional[str], r: Any) -> str:
    prefix = _venue_prefix(venue, name)
    if taste == "好吃":
        if venue == "校外小店":
            notes = _OUTSIDE_GOOD_NOTES.get(name, _OUTSIDE_GOOD_GENERAL)
        elif venue == "家":
            notes = _GOOD_HOME_NOTES
        else:
            notes = _GOOD_CANTEEN_NOTES
        return prefix + choice(r, notes)
    if taste == "还行":
        if venue == "校外小店":
            notes = _OUTSIDE_OK_NOTES
        elif venue == "家":
            notes = _OK_HOME_NOTES
        else:
            notes = _OK_CANTEEN_NOTES
        return prefix + choice(r, notes)
    # 难吃只从实际缺陷来，不把个人偏好、价格或心情写成难吃。
    assert defect, "难吃必须有具体缺陷"
    endings = _OUTSIDE_BAD_ENDINGS if venue == "校外小店" else _BAD_ENDINGS
    return prefix + defect + "，" + choice(r, endings)


def _result(dish: _Dish, venue: str, money: float, r: Any, *, meal: str, label: str,
            poor: bool, reason: str, quality: float) -> Dict[str, Any]:
    # quality 在整餐开头就抽好，菜单选了几次、钱多钱少都不改这一顿的品质。
    taste = _taste_of(quality)
    defect = dish.flaw if taste == "难吃" else None
    charge = round(max(0.0, min(float(dish.price), money)), 2)
    text = _compose_text(venue, dish.name, taste, defect, r)
    return {
        "name": dish.name, "venue": venue, "price": charge,
        "quality": quality, "taste": taste, "defect": defect,
        "reason": reason, "poor": bool(poor), "meal": meal, "label": label,
        "text": text,
    }


def _secondary(state: Any, slot: Any, r: Any, at_home: bool, quality: float) -> Dict[str, Any]:
    money = _money_of(state)
    meal, label = _meal_of(slot)

    if not at_home:
        # 中学在校没有外卖、小炒或临走买一份的自由：学校食堂当天有什么吃什么。
        poor = money < _STD_BASE[meal] + RESERVE
        if poor:
            dish = choice(r, _CAMPUS_BUDGET[meal])
            reason = "在校只能吃学校食堂，手头又紧，就打了份最便宜的"
        else:
            pool = _CAMPUS_DINNER if meal == "晚餐" else _CAMPUS_LUNCH
            if meal == "其他":
                pool = _CAMPUS_BREAKFAST
            dish = choice(r, pool)
            reason = "在校只能吃学校食堂，当天窗口有什么就打了什么"
        return _result(dish, "食堂", money, r, meal=meal, label=label, poor=poor, reason=reason, quality=quality)

    if meal == "其他":
        poor = money < _STD_BASE[meal] + RESERVE
        if poor:
            dish = choice(r, _HOME_BUDGET_BREAKFAST)
            reason = "早上在家吃，手头紧，就简单弄了点"
        else:
            dish = choice(r, _HOME_BREAKFAST)
            reason = "早上在家吃，家里的早饭有什么就吃什么"
        return _result(dish, "家", money, r, meal=meal, label=label, poor=poor, reason=reason, quality=quality)

    # 走读午饭、晚饭或放假在家的午晚餐：吃得起小店时，多数在家做饭，偶尔出去换口味。
    # 宽裕只说明有选择，不意味着在校外的每一顿都在下馆子；品质照样独立抽。
    out = [d for d in _OUTSIDE if d.price + RESERVE <= money]
    going_out = bool(out) and r.random() < _SECONDARY_HOME_OUTING_CHANCE
    if going_out:
        dish = choice(r, out)
        reason = "今天不在学校，手头也宽裕，去校外小店吃顿不一样的"
        return _result(dish, "校外小店", money, r, meal=meal, label=label, poor=False, reason=reason, quality=quality)
    poor = money < _STD_BASE[meal] + RESERVE
    if poor:
        dish = choice(r, _HOME_BUDGET)
        reason = "手头紧，今天在家吃，就着厨房里便宜的食材简单做了点"
    else:
        dish = choice(r, _HOME_REGULAR)
        reason = "今天在家吃，手头不算紧，家里做了顿平常的饭"
    return _result(dish, "家", money, r, meal=meal, label=label, poor=poor, reason=reason, quality=quality)


def _uni_weights(meal: str, money: float) -> Dict[str, float]:
    if meal == "其他":
        if money >= 35.0:
            return {_UNI_BASIC: 0.7, _UNI_SELF: 1.1, _UNI_SPECIAL: 0.0,
                    _UNI_STIRFRY: 0.0, _UNI_REGIONAL: 1.0}
        if money >= 20.0:
            return {_UNI_BASIC: 1.0, _UNI_SELF: 1.5, _UNI_SPECIAL: 0.0,
                    _UNI_STIRFRY: 0.0, _UNI_REGIONAL: 0.65}
        return {_UNI_BASIC: 1.8, _UNI_SELF: 1.2, _UNI_SPECIAL: 0.0,
                _UNI_STIRFRY: 0.0, _UNI_REGIONAL: 0.25}
    if money >= 40.0:
        return {_UNI_BASIC: 0.8, _UNI_SELF: 1.2, _UNI_SPECIAL: 1.25,
                _UNI_STIRFRY: 0.7, _UNI_REGIONAL: 1.1}
    if money >= 28.0:
        return {_UNI_BASIC: 0.9, _UNI_SELF: 1.7, _UNI_SPECIAL: 0.9,
                _UNI_STIRFRY: 0.1, _UNI_REGIONAL: 0.9}
    return {_UNI_BASIC: 1.2, _UNI_SELF: 1.8, _UNI_SPECIAL: 0.3,
            _UNI_STIRFRY: 0.02, _UNI_REGIONAL: 0.5}


def _pick_uni_canteen(r: Any, meal: str, money: float, *, poor: bool) -> _Dish:
    pool = _UNI_MENUS[meal]
    if poor:
        pool = tuple(d for d in pool if d.category == _UNI_BASIC) or pool
    else:
        # 预算够某些档，并不代表每个贵窗口都吃得起；只从吃得起的菜里抽。
        affordable = tuple(d for d in pool if d.price <= money)
        if affordable:
            pool = affordable
    weights = _uni_weights(meal, money)
    groups: Dict[str, List[_Dish]] = {}
    for dish in pool:
        groups.setdefault(dish.category, []).append(dish)
    categories = list(groups)
    # 未知新分类给一个基础权重，不会静默偏到别的窗口。
    category = weighted(r, [(cat, weights.get(cat, 0.5)) for cat in categories])
    return choice(r, groups[category])


def _university(state: Any, slot: Any, r: Any, at_home: bool, quality: float) -> Dict[str, Any]:
    money = _money_of(state)
    meal, label = _meal_of(slot)
    poor = money < _UNI_COMFORT[meal] + RESERVE
    reason_prefix = "生活费不多了" if poor else "卡里余额还够"

    # 在家不强制只吃家里；住校也不是顿顿只能食堂。大学自己决定今天去哪吃。
    # 余额紧时只会在家做便宜饭或去大学食堂的基础保障窗口。
    venue_roll = r.random()
    if at_home:
        if poor:
            venue = "家" if venue_roll < 0.42 else "食堂"
        elif meal != "其他" and venue_roll >= 0.82:
            venue = "校外小店"
        elif venue_roll < 0.62:
            venue = "食堂"
        else:
            venue = "家"
    else:
        venue = "校外小店" if (not poor and meal != "其他" and venue_roll < 0.12) else "食堂"

    if venue == "校外小店":
        eligible = [d for d in _OUTSIDE if d.price + RESERVE <= money]
        if eligible:
            dish = choice(r, eligible)
            reason = "大学没人盯着一日三餐，手头也宽裕，今天出校门换换口味"
            return _result(dish, venue, money, r, meal=meal, label=label,
                           poor=False, reason=reason, quality=quality)
        venue = "食堂"  # 计划在外面吃却发现不够宽裕，退回食堂，不让钱包透支

    if venue == "家":
        if poor:
            pool = _HOME_BUDGET_BREAKFAST if meal == "其他" else _HOME_BUDGET
            reason = "今天在家，生活费又紧，就自己简单做了点"
        else:
            pool = _HOME_BREAKFAST if meal == "其他" else _HOME_REGULAR
            reason = "今天在家，大学吃饭没人管，懒得往食堂跑就自己做了"
        dish = choice(r, pool)
        return _result(dish, "家", money, r, meal=meal, label=label,
                       poor=poor, reason=reason, quality=quality)

    dish = _pick_uni_canteen(r, meal, money, poor=poor)
    if poor:
        reason = "%s，先去大学食堂的基础保障窗口吃一顿" % reason_prefix
    else:
        reason = "%s，大学食堂的%s今天有%s，就点了这份" % (reason_prefix, dish.category, dish.name)
    return _result(dish, "食堂", money, r, meal=meal, label=label,
                   poor=poor, reason=reason, quality=quality)


def plan_meal(state: Any, slot: Any, r: Any, *, at_home: bool) -> Dict[str, Any]:
    """规划一餐；只消耗传入的随机流，不修改 state，也不替调用方扣款。

    `at_home` 表示此刻不在学校（走读回家、周末/假期在家），不代表她一定正在
    家里吃。初高中：在校固定食堂；在家早饭在家中，午晚饭多数在家做（紧时
    用更便宜的家常食材），吃得起的宽裕日子偶尔去校外小店换口味，并非顿顿
    都出门。大学：不受此限制，食堂有多档位窗口，在家也可去食堂，余额足够
    还可出校门或自己做饭。

    返回的 `price` 是这一顿实际应从钱包扣的金额（不会超过现有余额，也不
    会为负）；`poor` 表示手头紧、选择了节俭档。`taste` 由已四舍五入的
    `quality` 映射：>=0.66 好吃，>=0.38 还行，<0.38 难吃；只有难吃才有
    `defect`（其余为 None）。`meal` 保留旧 meta 的中文口径（早饭叫“其他”），
    `label` 是人话餐段，`text` 自然叙述，必含菜名和实际场所。
    """
    # 不同学段的槽位同样可能是“午饭/午餐”，按名字模糊识餐比只认某个 id
    # 更适合身体轮询和测试替身；没有可识别名字就按普通一餐处理。
    # 品质先占用本次随机流的第一组数；后面菜品怎么选，都不改变“这一顿本身”的抽样。
    quality = _quality_of(r)
    stage = _stage_of(state)
    if stage == "college":
        return _university(state, slot, r, bool(at_home), quality)
    return _secondary(state, slot, r, bool(at_home), quality)


__all__ = ["plan_meal"]

