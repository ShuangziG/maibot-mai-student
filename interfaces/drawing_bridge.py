# -*- coding: utf-8 -*-
"""拍照发图桥（方案 B）：只提供「绘图插件可用性探测、挑事件、画面描述」。

现在的随拍不再由学生侧通过联动 API 带 stream_id 后台直发裸图，而是：
1. 学生侧发现一件值得分享的生活小事，拼成一股「想拍张照给 TA 看看」的趋势；
2. 趋势走和主动开口同一套门槛（proactive_enabled、作息/课堂免打扰、尝试间隔），
   经 ctx.maisaka.proactive.trigger 递给 planner；
3. 由 planner 自己决定说不说、画不画——想画就调用绘图插件自带的聊天工具 draw
   （draw 由绘图插件投递到当前会话），并自然配上她想说的那句话。

本模块因此不再提交绘图任务、不做后台 recover 记账，也不自己往聊天里发图片字节。
全程不抛异常：绘图插件不在、联动开关没开，只是这次不产生随拍冲动。
"""
from __future__ import annotations

import asyncio
import random
from typing import Any, Dict, Optional, Sequence, Tuple

try:  # 宿主按包加载：<plugin>.interfaces.drawing_bridge
    from ..core import calendar as calendar_mod
except ImportError:  # pragma: no cover - 冒烟/单测以插件目录为根
    from core import calendar as calendar_mod

DRAWING_PLUGIN_ID = "maimai-drawpic-plugin"

#: 每类活动可拍的画面池。只放贴合这一类事情的「眼前一角」，不串池。
_SCENES: Dict[str, Tuple[str, ...]] = {
    "outdoors": (
        "楼下小卖部门口的天空和电线",
        "小区里走到一半的路灯和树影",
        "傍晚回家路上的巷子口",
        "阳台上能看见的那一小块天",
    ),
    "meal": (
        "刚端上桌的那份热饭",
        "校门口小店端上来的晚餐",
        "吃到一半、还冒着热气的餐盘",
    ),
    "study": (
        "台灯下摊开的习题册和写到一半的笔",
        "压着草稿纸的错题本和荧光笔",
        "堆在桌角的一摞课本和卷子",
    ),
    "hobby": (
        "书桌上摊开的手工材料一角",
        "摊在桌边、还没收起来的小玩意儿",
    ),
    "free": (
        "手里亮着的手机屏幕一角",
        "靠在床头随手看到的桌面一角",
        "窗外刚好好看的一小片云",
    ),
    # 假期/春节画面：年夜饭、春联、雪景等具体物，不写抽象词
    "holiday": (
        "刚贴好的红春联和门框上的福字",
        "桌上摆得满满当当的年夜饭，清蒸鱼和饺子冒着热气",
        "窗外飘雪，楼下屋檐下挂着的红灯笼",
        "年货袋里露出来的砂糖橘、瓜子和糖果",
        "茶几上摆好的果盘、瓜子和春晚亮着的电视屏幕一角",
        "手里刚拆开的压岁红包",
    ),
}

#: 按事件里的关键词优先挑最贴切的场景（避免看新闻却抽到游戏屏幕、拼模型却抽到作业本）。
_KEYWORD_SCENES: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("模型", "高达", "胶", "拼"), "桌上摊开的模型零件、剪钳和拼到一半的那件"),
    (("新闻", "热搜", "资讯"), "手里亮着屏幕的手机，正停在刚看的那条新闻页面"),
    (("画", "涂鸦", "彩铅", "水彩", "素描"), "摊开的画纸、压着的参考图和一盒彩铅"),
    (("游戏", "排位", "手柄"), "屏幕里还没退出的游戏画面和手边的手柄"),
    (("代码", "程序", "报错"), "亮着代码编辑器的屏幕和键盘一角"),
    (("歌", "音乐", "耳机"), "搭在颈边的耳机和亮着播放页的屏幕"),
    (("小说", "看书", "翻书", "书页"), "摊开的那本书和夹在里面的书签"),
    (("投篮", "篮球", "球场", "散步", "下楼"), "傍晚楼下球场边的灯和刚走过的那条路"),
    (("年夜饭", "饺子", "鱼"), "桌上摆得满满当当的年夜饭，清蒸鱼和饺子冒着热气"),
    (("春联", "福字"), "刚贴好的红春联和门框上的福字"),
    (("红包", "压岁钱"), "手里刚拆开的压岁红包"),
    (("雪",), "窗外飘雪，楼下屋檐下挂着的红灯笼"),
)

#: 自拍画面（她自己出镜，供 planner 写 draw prompt 时参考）。
_SELFIE_SCENES: Tuple[str, ...] = (
    "对着镜子随手举手机来了一张",
    "坐在书桌前抬手自拍了一张",
    "出门前沿街随手给自己拍了一张",
)


# ---------------------------------------------------------------- 探测

async def available(ctx: Any) -> bool:
    """绘图插件装没装、联动开关开没开。只读探测，结果由调用方缓存。"""
    try:
        async with asyncio.timeout(6.0):
            response = await ctx.api.call(DRAWING_PLUGIN_ID + ".drawpic_models")
    except Exception:  # noqa: BLE001 - 不在线/没装/联动关闭都算不可用
        return False
    return isinstance(response, dict) and bool(response.get("models"))


# ---------------------------------------------------------------- 挑事件、写画面描述

_TAG_TO_KIND: Dict[str, str] = {
    "outdoors": "outdoors",
    "meal": "meal",
    "hobby": "hobby",
    "study": "study",
    "rest": "free",
    "scroll": "free",
    "social": "free",
    "chores": "free",
}


def pick_photo_event(events: Sequence[Any]) -> Optional[Tuple[str, str]]:
    """从本轮事件里挑一条可拍的：自由生活、吃饭和明确标了 `photo_scene` 的假期画面。

    返回 (kind, 事件原文)；没有可拍的就 None。课堂、考试不拍——那些轮不到她掏手机。
    注意：现在的随拍从自由时段和吃饭事件里挑，课堂/上课时段本身也不会产生 free_time。
    """
    for event in events:
        if not getattr(event, "text", ""):
            continue
        meta = getattr(event, "meta", None)
        if not isinstance(meta, dict):
            continue
        text = str(getattr(event, "text", "")).strip()
        if not text:
            continue
        # 刚摆上书桌的 AI 周边小物（手办/吧唧/亚克力挂件）：优先按具体外观文字拍小物特写，不画她自己
        pt_key = str(meta.get("photo_trinket") or "").strip()
        if pt_key:
            return "trinket:" + pt_key, text
        explicit = str(meta.get("photo_scene") or "")
        if explicit in _SCENES:
            return explicit, text
        if not meta.get("free_time"):
            continue
        tag = str(meta.get("intent_tag") or meta.get("trend") or "")
        kind = _TAG_TO_KIND.get(tag)
        if kind is None:
            continue
        # 假期里的普通出门/宅家随拍，三分之一概率用节日画面（按文本确定性判定）
        if kind in ("outdoors", "free"):
            try:
                from datetime import date as _date
                ev_day = _date.fromisoformat(str(getattr(event, "at", "") or "")[:10])
                on_holiday = bool(calendar_mod.holiday_name(ev_day))
            except ValueError:
                on_holiday = False
            if on_holiday and sum(ord(ch) for ch in text) % 3 == 0:
                return "holiday", text
        return kind, text
    return None


def _scene_for(kind: str, text: str) -> str:
    """按关键词优先挑贴合事件的场景，挑不到再用局部随机（不污染全局 random）。"""
    for words, scene in _KEYWORD_SCENES:
        if any(w in text for w in words):
            return scene
    pool = _SCENES.get(kind) or _SCENES["free"]
    return random.Random("%s:%s" % (kind, text)).choice(pool)


def _excerpt(text: str, limit: int = 40) -> str:
    """取一小段通顺原文：优先在标点处收尾，绝不把一句话从词中间切 24 个字。"""
    clean = " ".join(str(text or "").split()).strip("。！!？?；;")
    if len(clean) <= limit:
        return clean
    cut = max(clean.rfind(p, 0, limit + 1) for p in ("，", "、", "；", " "))
    if cut >= 10:
        return clean[:cut]
    return clean[:limit]


def build_prompt(kind: str, text: str, roll: float, selfie_chance: float) -> Tuple[str, bool]:
    """生成一段给 planner 参考的「画面感觉」描述。返回 (描述, 是否自拍)。

    注意返回值不再直接当 API prompt 提交给绘图接口，而是作为随拍趋势的事实细节交给
    planner，由 planner 结合 draw 工具组织成真正的绘图 prompt 并配话。roll 只决定是否
    自拍；场景挑选按文本局部随机，稳定且贴合事件。
    例外：kind 为 `trinket:<摆件key>` 时，直接返回该摆件内置的文字外观与材质描述
    （`stuff.trinket_photo_prompt`），且 is_selfie 恒为 False。
    """
    if kind.startswith("trinket:"):
        try:
            from ..sim import stuff as stuff_mod
        except ImportError:  # pragma: no cover
            from sim import stuff as stuff_mod
        spec = stuff_mod.TRINKET_BY_KEY.get(kind.split(":", 1)[1])
        prompt = stuff_mod.trinket_photo_prompt(spec) if spec is not None else ""
        if prompt:
            return prompt, False
    scene = _scene_for(kind, text)
    excerpt = _excerpt(text)
    if roll < selfie_chance:
        pose = random.Random("selfie:%s" % text).choice(_SELFIE_SCENES)
        desc = (
            "手机前置自拍，她自己出镜：%s，背景是%s（她刚经历了：%s）。"
            "自然光线、真实生活感，画面里不要出现可读文字或水印"
            % (pose, scene, excerpt)
        )
        return desc, True
    desc = (
        "手机随手拍的生活一角：%s，正是她刚经历的「%s」现场。"
        "自然光线、真实生活感，画面里不要出现可读文字或水印"
        % (scene, excerpt)
    )
    return desc, False
