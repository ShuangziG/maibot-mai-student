# -*- coding: utf-8 -*-
"""游戏定向抽取语料在本插件里的消费层。

四件事，全部确定性、可重放：
- 父母路线：按世界种子固定一条，给家里的妈妈互动换对应台词；
- 人格特质：按世界种子 + NPC id 固定，用于关系显示与互动倾向加权；
- 每日一句：按日期从 25 条学习吐槽里选一句；
- 校园手记：每天第一次自由时间解锁一条日记，记在 state.evolution 里，
  WebUI 的今日页与回忆页会展示，最多 40 条、解锁完从头轮。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

try:
    from ..core.rng import rng_for
    from . import game_flavor_data as D
except ImportError:  # pragma: no cover - 单测以插件目录为根
    from core.rng import rng_for
    from sim import game_flavor_data as D

STORE_KEY = "game_flavor"
FAMILY_KEY = "family"

#: 父母路线 -> 台词槽位。relations 在家跟妈妈互动时按互动类型取。
PARENT_SLOT_BY_INTERACTION = {
    "asked_score": "task",
    "compared": "task",
    "lend_money": "facereward",
    "chat": "work",
}

#: 人格特质对互动倾向的影响：负面/正面互动权重系数
TRAIT_BIAS = {
    "敏感": (1.15, 0.92), "多疑": (1.25, 0.85), "自卑": (1.05, 0.90),
    "懦弱": (0.90, 1.00), "暴躁": (1.35, 0.82), "冷漠": (1.10, 0.88),
    "自私": (1.15, 0.88), "任性": (1.15, 0.90), "悲观": (1.10, 0.88),
    "脆弱": (1.05, 0.95), "妒忌": (1.30, 0.85), "自强": (0.88, 1.15),
    "果断": (0.95, 1.08), "勇敢": (0.85, 1.12), "正直": (0.90, 1.12),
    "坚韧": (0.85, 1.10), "激情四射": (1.00, 1.15), "理性": (0.90, 1.06),
}

#: 校园日记对应常见的自由时间活动标签（命中时优先解锁），没有命中就从剩余里抽。
DIARY_TAG_WORDS = {
    "study": ("数学", "背诵", "作业", "考试", "英语", "补课", "实验", "不会做", "忘交"),
    "snack": ("辣条", "食堂", "煎饼", "西瓜", "面"),
    "outdoors": ("800米", "跑", "体育", "课间操", "艺术节", "社团", "暑假"),
    "hobby": ("手办", "暑假", "看电影", "恐怖片", "焰火", "兴趣班"),
    "chores": ("大扫除", "值日", "擦黑板", "黑板报"),
    "social": ("吵架", "朋友圈", "同桌", "纪律委员", "批评", "吃瓜"),
}

#: 游戏 TableSOSkill(type=7) 里的居家运动 -> 自由时间句子。
SPORT_SCENES = {
    "仰卧起坐": ("hobby", "跟着视频做了几组仰卧起坐，做到一半腰使不上劲，改成手撑膝盖慢慢起来了", ("afternoon", "evening")),
    "卷腹": ("hobby", "铺开垫子做了几组卷腹，下巴一收脖子就使劲，做完拿手按了按肚子", ("afternoon", "evening")),
    "体能训练": ("hobby", "跟着视频练了会儿体能，开合跳跳到杯子里的水直晃，头发汗湿贴在额头上", ("afternoon", "evening")),
    "投篮": ("outdoors", "下楼在球场投了会儿篮，投进第二个空心球才收手，捡球时手心全是灰", ("afternoon", "evening")),
    "长跑": ("outdoors", "绕小区慢跑了两圈，回来时汗把耳机线都打湿了，天也暗了", ("afternoon", "evening")),
    "三步上篮": ("outdoors", "在楼下空场练了几次三步上篮，不是走步就是砸筐，最后一球总算擦板进了", ("afternoon", "evening")),
}


def sports_pool():
    """把抽取到的居家运动转成 home_life 的句子池条目。"""
    rows = []
    for item in D.HOME_SPORTS:
        scene = SPORT_SCENES.get(str(item.get("name", "")))
        if not scene:
            continue
        tag, text, periods = scene
        rows.append((tag, text, ("any",), tuple(periods)))
    return tuple(rows)


def _seed(state: Any) -> int:
    return int(getattr(getattr(state, "meta", None), "seed", 0) or 0)


def _evo(state: Any) -> Optional[Dict[str, Any]]:
    evo = getattr(state, "evolution", None)
    return evo if isinstance(evo, dict) else None


def parent_style(state: Any, *, remember: bool = True) -> Dict[str, Any]:
    """世界固定的父母路线（TableSOParentType）。"""
    evo = _evo(state)
    style_id = None
    if evo is not None:
        family = evo.get(FAMILY_KEY)
        if isinstance(family, dict):
            style_id = family.get("style_id")
    for row in D.PARENT_STYLES:
        if style_id == row["id"]:
            return row
    r = rng_for(_seed(state), "parent_style")
    row = D.PARENT_STYLES[r.randrange(len(D.PARENT_STYLES))]
    if remember and evo is not None:
        family = evo.get(FAMILY_KEY)
        if not isinstance(family, dict):
            family = {}
            evo[FAMILY_KEY] = family
        family["style_id"] = row["id"]
        family["style"] = row["name"]
    return row


def family_view(state: Any) -> Dict[str, Any]:
    row = parent_style(state, remember=False)
    return {"id": row["id"], "name": row["name"], "desc": row["desc"]}


def parent_line(state: Any, interaction_key: str, r: Any) -> str:
    """妈妈在家时按互动类型抽一句路线台词；抽不中返回空串走原句。"""
    slot = PARENT_SLOT_BY_INTERACTION.get(str(interaction_key or ""))
    if not slot:
        return ""
    if r.randrange(2) != 0:
        return ""
    row = parent_style(state)
    return str(row.get(slot) or "")


def trait_of(state: Any, npc: Any) -> Dict[str, Any]:
    """每个 NPC 一条固定人格特质；用户不参与抽签。"""
    if str(getattr(npc, "id", "")) == "user":
        return {"name": "", "desc": ""}
    r = rng_for(_seed(state), "trait", str(getattr(npc, "id", "")))
    row = D.TRAITS[r.randrange(len(D.TRAITS))]
    return {"id": row["id"], "name": row["name"], "desc": row["desc"]}


def trait_weight(state: Any, npc: Any, negative: bool) -> float:
    trait = trait_of(state, npc)
    bias = TRAIT_BIAS.get(str(trait.get("name", "")))
    if not bias:
        return 1.0
    return float(bias[0] if negative else bias[1])


def quote_for(state: Any, day: str) -> Dict[str, Any]:
    """按日期固定一句学习吐槽金句。"""
    if not D.QUOTES:
        return {"id": 0, "text": ""}
    r = rng_for(_seed(state), "flavor_quote", str(day or ""))
    return dict(D.QUOTES[r.randrange(len(D.QUOTES))])


def observe(state: Any, tag: str, r: Any, *, day: str = "") -> Optional[Dict[str, Any]]:
    """每天第一次自由时间解锁一条校园日记，并返回最新手记。"""
    evo = _evo(state)
    if evo is None:
        return None
    store = evo.get(STORE_KEY)
    if not isinstance(store, dict):
        store = {}
        evo[STORE_KEY] = store
    day_text = str(day or "")[:10]
    seen = [int(x) for x in (store.get("diary_seen") or []) if str(x).isdigit()]
    latest = store.get("latest") if isinstance(store.get("latest"), dict) else None
    if day_text and store.get("last_day") == day_text and latest:
        return dict(latest)
    unseen = [row for row in D.DIARIES if int(row["id"]) not in seen]
    if not unseen:
        seen = []
        unseen = list(D.DIARIES)
    words = DIARY_TAG_WORDS.get(str(tag or ""), ())
    preferred = [row for row in unseen
                 if any(w in (row["title"] + row["text"]) for w in words)]
    pool = preferred or unseen
    chosen = pool[r.randrange(len(pool))]
    seen.append(int(chosen["id"]))
    latest = {
        "id": int(chosen["id"]), "type": int(chosen.get("type", 0)),
        "title": str(chosen["title"]), "text": str(chosen["text"]),
        "day": day_text,
    }
    store["diary_seen"] = seen
    store["last_day"] = day_text
    store["latest"] = latest
    return dict(latest)


def view(state: Any, day: str = "") -> Dict[str, Any]:
    """只读手记视图：最新日记、已解锁数量、今天那句金句、父母路线。"""
    evo = _evo(state)
    store = evo.get(STORE_KEY) if evo is not None else None
    latest = store.get("latest") if isinstance(store, dict) and isinstance(store.get("latest"), dict) else None
    seen = store.get("diary_seen") if isinstance(store, dict) and isinstance(store.get("diary_seen"), list) else []
    return {
        "diary": dict(latest) if latest else None,
        "seen": len(seen),
        "total": len(D.DIARIES),
        "quote": quote_for(state, day),
        "family": family_view(state),
    }


__all__ = [
    "STORE_KEY", "PARENT_SLOT_BY_INTERACTION", "TRAIT_BIAS", "SPORT_SCENES",
    "sports_pool", "parent_style", "family_view", "parent_line",
    "trait_of", "trait_weight", "quote_for", "observe", "view",
]
