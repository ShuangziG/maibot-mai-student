# -*- coding: utf-8 -*-
"""主动开口：不是「有事发生了就播报」，而是「她想跟你说话」。

上一版的主动说话只有一个来源——挑一条 weight 最高的事件发出去，而且
`target_qq` 默认留空，等于她永远不开口。两个问题叠在一起：
既没有动机（没事就不说），也没有出口（没配置就不发）。

这里换成和麦织同构的两段：

1. **冲动从哪来**（impulses）：事件只是其中一种。更常见的是
   「自己的事做完了想告诉你」「有个念头想问你」「今天累得想抱怨一句」。
2. **该不该说**（gate）：一条链，任何一环不过就沉默——沉默是正常的。
   时段窗口 → 她自己的状态（睡着/上课不打扰）→ 今日额度 → 冷却间隔 → 值得一说的门槛。
3. **说什么**（decide）：模型决定「说还是不说」并写成一条消息；
   模型不接、返回乱七八糟、编出学校场景，就退回一句本地兜底话，或者干脆不说。

安全边界：和 voice/narrative 一致——永不抛异常，最差等于这次没说话。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

try:
    from ..core import intent as intent_mod
    from ..core import stages as stages_mod
except ImportError:  # pragma: no cover - 单测以插件目录为根
    from core import intent as intent_mod
    from core import stages as stages_mod

__all__ = ["Impulse", "candidates", "gate", "build_prompt", "parse", "fallback",
           "decide"]

#: 这些词只属于学校。事实里没有的话，模型自己写出来就说明它在编校内剧情。
SCHOOL_WORDS = intent_mod.SCHOOL_WORDS

_NUM_RE = re.compile(r"[0-9]+")
_FENCE = chr(96) * 3
_FENCE_RE = re.compile(re.escape(_FENCE) + r".*?" + re.escape(_FENCE), re.S)

_PROMPT_BAN = ("抱歉", "对不起", "无法", "作为AI", "作为一个", "语言模型", "我不能",
               "prompt", "system")


@dataclass
class Impulse:
    """一股想说话的冲动。fact 是事实，模型只能在这个事实里换说法。"""

    kind: str            # event / thread / wish / state / photo / greeting / stuff
    why: str             # 为什么要说（WebUI 那张便签底下那行小字）
    fact: str            # 事实原文
    weight: float = 0.6
    valence: float = 0.0
    ref_id: str = ""     # 线程类冲动的 thread_id（用于同进度去重）
    bucket: str = ""     # 线程分享的阶段桶（near_done / interrupted）
    hint: str = ""       # 只递给 planner 的补充提示（如 photo 的绘图工具建议），不进直发文案
    event_text: str = "" # photo 冲动对应的原始事件文本（账本同日去重用）

    def to_dict(self) -> Dict[str, Any]:
        return {"kind": self.kind, "why": self.why, "fact": self.fact,
                "weight": round(float(self.weight), 3),
                "valence": round(float(self.valence), 3)}


# ---------------------------------------------------------------- 冲动从哪来

def _needs(state: Any) -> Dict[str, float]:
    needs = getattr(state, "needs", None)
    out: Dict[str, float] = {}
    for key in ("fatigue", "sleep_debt", "hunger", "stress", "mood"):
        try:
            out[key] = max(0.0, min(1.0, float(getattr(needs, key, 0.4))))
        except (TypeError, ValueError):
            out[key] = 0.4
    return out


def candidates(state: Any, events: Sequence[Any], *, threshold: float = 0.55,
               now: Optional[datetime] = None) -> List[Impulse]:
    """此刻她可能想说的话，按分量从高到低。空列表 = 没什么想说的，沉默是对的。"""
    out: List[Impulse] = []
    for ev in list(events or []):
        text = str(getattr(ev, "text", "") or "").strip()
        weight = float(getattr(ev, "weight", 1.0) or 1.0)
        if not text or weight < threshold:
            continue
        meta = getattr(ev, "meta", None)
        why = "刚发生了一件事"
        if isinstance(meta, dict) and meta.get("intent"):
            why = str(meta.get("why") or "她自己的事有了进展")
        out.append(Impulse("event", why, text, weight,
                           float(getattr(ev, "valence", 0.0) or 0.0)))

    shared_threads = intent_mod.thread_shares_today(
        state, now.date() if now is not None else datetime.now().date())
    for row in intent_mod.threads(state):
        if str(row.get("status") or "") != "active":
            continue
        title = str(row.get("title") or "")
        if not title:
            continue
        tid = str(row.get("id") or "")
        progress = float(row.get("progress") or 0.0)
        # 只有真的接近尾声（>=85%）才说「快弄完了」；60% 就喊快完，还得磨好几个段
        if progress >= 0.85:
            bucket = "near_done"
            if shared_threads.get(tid) == bucket:
                continue
            out.append(Impulse(
                "thread", "自己那件事快弄完了，想告诉你",
                "「%s」已经弄了 %d 段，快要弄完了" % (title, int(row.get("segments") or 1)),
                0.50 + 0.25 * progress, 0.3, ref_id=tid, bucket=bucket))
        elif row.get("interrupted") and progress >= 0.2:
            bucket = "interrupted"
            if shared_threads.get(tid) == bucket:
                continue
            out.append(Impulse(
                "thread", "被打断了，想说一句",
                "「%s」做了几段被打断了，这会儿还没弄完" % title,
                0.56, -0.1, ref_id=tid, bucket=bucket))

    for row in intent_mod.wishes(state):
        if str(row.get("status") or "") not in ("todo", "dragging"):
            continue
        text = str(row.get("text") or "")
        if (not text or str(row.get("tag") or "") != "social"
                or not intent_mod.social_wanted(state)):
            continue
        out.append(Impulse("wish", "有个念头想问你", "今天想：%s" % text, 0.6, 0.1))

    n = _needs(state)
    if n["fatigue"] >= 0.7 or n["sleep_debt"] >= 0.7:
        out.append(Impulse("state", "累得想抱怨一句", "今天特别累，不太想动", 0.58, -0.2))
    elif n["mood"] >= 0.7 and n["stress"] <= 0.4:
        out.append(Impulse("state", "心情不错，想说一声", "今天心情还挺好的", 0.52, 0.3))

    try:
        from ..sim import stuff as stuff_mod
    except ImportError:  # pragma: no cover - 单测以插件目录为根
        from sim import stuff as stuff_mod
    when = now if now is not None else datetime.now()
    for talk_id, why, fact, weight in stuff_mod.pending_talks(state, when):
        if weight >= float(threshold):
            out.append(Impulse("stuff", why, fact, weight, 0.15, ref_id=talk_id))

    out.sort(key=lambda item: -float(item.weight))
    return out


# ---------------------------------------------------------------- 该不该说

def gate(state: Any, cfg: Any, now: datetime, *, slot_kind: str = "",
         quiet_in_class: bool = True, ignore_hours: bool = False) -> Optional[str]:
    """返回拦住她的理由；None 表示可以开口。顺序就是优先级。

    ignore_hours=True 只跳过 start_hour/end_hour（早晚安按她真实起床/入睡锚点走），
    睡着、上课免打扰、每日上限、最短间隔仍然照常生效。
    """
    if not bool(getattr(cfg, "proactive_enabled", True)):
        return "主动说话被关掉了"
    if not ignore_hours:
        start_hour = int(getattr(cfg, "start_hour", 7) or 0)
        end_hour = int(getattr(cfg, "end_hour", 22) or 22)
        if now.hour < start_hour:
            return "还没到说话的点"
        if now.hour >= end_hour:
            # 到点以后不是一律闭嘴：她还醒着、又在自由时间里（熬夜/周末）就还能说
            awake = slot_kind in ("free", "break", "meal", "rest")
            if not (awake and now.hour <= 23):
                return "已经到睡觉的点了"
    if quiet_in_class and slot_kind in ("class", "study", "exam"):
        return "在上课，不打扰"
    if slot_kind == "sleep":
        return "睡着了"
    limit = int(getattr(cfg, "daily_limit", 6) or 0)
    if limit <= 0:
        return "今日额度是 0"
    if intent_mod.said_today(state, now.date()) >= limit:
        return "今天已经说得够多了"
    gap = int(getattr(cfg, "min_gap_minutes", 45) or 0)
    if gap > 0:
        last = str(intent_mod.said(state).get("last_at") or "")
        try:
            since = (now - datetime.fromisoformat(last)).total_seconds() / 60.0
        except (TypeError, ValueError):
            since = 1e9
        if since < gap:
            return "刚说过，缓一会儿"
    return None


# ---------------------------------------------------------------- 说什么

def fallback(impulse: Impulse) -> str:
    """模型不接时的一句话。事实照抄，只加个语气。"""
    fact = str(impulse.fact or "").strip()
    if impulse.kind == "event":
        return fact
    if impulse.kind == "thread":
        return fact + "。"
    if impulse.kind == "wish":
        return "对了，%s，你觉得呢？" % fact.replace("今天想：", "")
    if impulse.kind == "state":
        return fact + "。"
    if impulse.kind == "photo":
        # 拍照冲动只走 planner（由 planner 决定是否调绘图工具），绝不拿裸文字谎称拍了照
        return ""
    if impulse.kind == "greeting":
        # 只在模型和 planner 都不接时才用的极短兜底，不是常规台词
        return "晚安" if str(impulse.ref_id or "") == "night" else "早安"
    if impulse.kind == "stuff":
        # 事实本身已是短句（在宿舍/家里吃了什么或买了什么，或「只是想要根本没买」），照实转述不编
        return fact[:60]
    return fact


def build_prompt(impulse: Impulse, state: Any) -> str:
    """让模型决定说不说、并写成一条像微信的话。只许在事实里换说法。"""
    self_state = getattr(state, "self_state", None)
    name = str(getattr(self_state, "nickname", "") or "她")
    n = _needs(state)
    stage = stages_mod.stage_of_state(state)
    grade = stages_mod.grade_label(stage, getattr(getattr(state, "career", None), "grade", 1))
    if stage == "college":
        major = str(getattr(getattr(state, "career", None), "major", "") or "还没定专业")
        who = "%s，%s，读%s，专业是%s" % (name, stages_mod.stage_label(stage), grade, major)
        mood_note = "大学里没人盯着你上自习，课余随自己安排，不用端着'好学生'的架子。"
    elif stage == "junior":
        who = "%s，%s，读%s" % (name, stages_mod.stage_label(stage), grade)
        mood_note = "还是个初中生，说话直白、有好奇心，别写成早熟的大人。"
    else:
        who = "%s，%s，读%s" % (name, stages_mod.stage_label(stage), grade)
        mood_note = "课余有自己的爱好，也有不想做题的时候，别三句不离分数。"
    if impulse.kind == "greeting":
        judge = [
            "# 判断",
            "她想主动道一句早晚安，照常发一句即可（只有情绪特别差到不想说话时 send = false）：",
            "- 发的话写 2 到 40 个字，可以就是「早」「晚安」，也可以顺手带一句此刻的真实小事；",
        ]
        style_extra = "- 这是随口问候，越短越自然，别写成小作文或打卡汇报；"
    elif impulse.kind == "stuff":
        judge = [
            "# 判断",
            "她想随口跟你念叨一句书桌角的小摆件、刚拆的零食、新买或你送的衣服，或者有点想买的东西：",
            "- 值得发：send = true，写一条 8 到 40 个字的消息；",
            "- 太琐碎、或者这会儿不想说：send = false，text 留空。",
        ]
        style_extra = ("- 严格分清「已经买了/收到了」和「只是想买还没下单」：事实里说了没下单、太冒险，"
                       "就绝不能写成已经买了、下单了或收到了；来源是「你送的」就照实说是对方送的；")
    else:
        judge = [
            "# 判断",
            "先判断这件事值不值得专门发一条消息：",
            "- 值得：send = true，并写一条 8 到 40 个字的消息；",
            "- 不值得（太琐碎、说了没意思、只是自己发呆）：send = false，text 留空。",
        ]
        style_extra = "- 可以带一点情绪，但不要煽情。"
    return "\n".join([
        "# 你是谁",
        "你是%s。你正在用手机给一个你在乎的人发消息。" % who,
        mood_note,
        "",
        "# 此刻想说的话（事实，不许改成别的事）",
        impulse.fact,
        "",
        "# 为什么想说",
        impulse.why,
        "",
        "# 她此刻的状态",
        "- 疲劳 %.2f，心情 %.2f，压力 %.2f" % (n["fatigue"], n["mood"], n["stress"]),
        "",
        *judge,
        "",
        "# 风格",
        "- 第一人称，口语，像微信聊天，不要像作文；",
        "- 不用 emoji，不用网络烂梗，不要感叹号连发；",
        style_extra,
        "",
        "# 禁止",
        "- 不许出现事实里没有的人名、地名、数字、时间点；",
        "- 不许编学校场景（教室、晚自习、食堂、宿舍、考试），除非事实里本来就有；",
        "- 不许解释、不许分点、不许加引号、不许输出代码块。",
        "",
        "# 输出",
        '只输出一行 JSON，格式：{"send": true, "text": "这里写消息"}',
    ])


def parse(raw: Any) -> Optional[Dict[str, Any]]:
    """把模型的回话收成 {"send": bool, "text": str}；认不出就 None。"""
    if not isinstance(raw, str):
        return None
    text = raw.replace("\ufeff", "").strip()
    if not text:
        return None
    # 模型爱把 JSON 包在 ```json 里：把围栏去掉，内容留着
    text = re.sub(re.escape(_FENCE) + r"[a-zA-Z]*", " ", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    send = data.get("send")
    if not isinstance(send, bool):
        return None
    body = data.get("text")
    return {"send": send, "text": body if isinstance(body, str) else ""}


def accept(text: str, impulse: Impulse) -> bool:
    """硬校验模型写的那句话。编了事实、写了学校场景、长度离谱 —— 一律不收。"""
    body = str(text or "").strip()
    if not body:
        return False
    if any(mark in body for mark in _PROMPT_BAN):
        return False
    if "\n" in body or "{" in body or "}" in body:
        return False
    if impulse.kind == "greeting":
        min_len, max_len = 2, 45
    else:
        min_len, max_len = 6, 60
    if not (min_len <= len(body) <= max_len):
        return False
    if any(word in body for word in SCHOOL_WORDS) and not any(
            word in impulse.fact for word in SCHOOL_WORDS):
        return False
    if set(_NUM_RE.findall(body)) - set(_NUM_RE.findall(impulse.fact)):
        return False
    return True


async def _call(fn: Any, timeout: float) -> str:
    result = fn()
    if inspect.isawaitable(result):
        return await asyncio.wait_for(result, max(0.01, float(timeout)))
    return result


async def decide(impulse: Impulse, state: Any, generate: Any, *,
                 enabled: bool = True, timeout: float = 12.0,
                 task_name: str = "utils") -> Optional[str]:
    """返回要发出去的那句话；None 表示这次不说。**永不抛异常**。"""
    if impulse is None:
        return None
    if not enabled or not callable(generate):
        return fallback(impulse)
    try:
        prompt = build_prompt(impulse, state)
    except Exception:  # noqa: BLE001
        return fallback(impulse)
    try:
        raw = await _call(lambda: generate(prompt, task_name), timeout)
    except TypeError:
        try:
            raw = await _call(lambda: generate(prompt), timeout)
        except Exception:  # noqa: BLE001
            return fallback(impulse)
    except Exception:  # noqa: BLE001 - 超时/报错/额度用完：退回本地那句话
        return fallback(impulse)
    data = parse(raw)
    if data is None:
        return fallback(impulse)
    if not data.get("send"):
        return None
    text = str(data.get("text") or "").strip()
    return text if accept(text, impulse) else fallback(impulse)
