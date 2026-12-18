# -*- coding: utf-8 -*-
"""自由时间的叙事：把「在家的这件小事」写成她自己的话。

和 voice/narrative.py 的分工：
- narrative.py 写的是**课上**发生了什么（锚在科目、老师、第几节）；
- 这里写的是**离校之后**：周末、放学回家、假期。没有课、没有老师、没有晚自习。

为什么不用 polish：
- polish 只允许「换措辞」，事实一句不能动，写不出「她这会儿在干嘛」；
- 自由时间本来就不该有剧本，方向由 sim/home_life.py 给，具体写成什么样交给模型。

安全边界（和 narrative 一致）：
- 模型超时、报错、返回多段、写进学校场景、编出人名/数字 —— 一律丢弃，用原句兜底；
- 所以调用方可以无条件 await，最差等于没接 LLM。
"""
from __future__ import annotations

import asyncio
import inspect
import re
from typing import Any, List, Mapping, Sequence

try:
    from voice.templates import resolve_stage
except ImportError:
    from .templates import resolve_stage

__all__ = ["narrate", "build_prompt", "BAN_WORDS"]

#: 这些词只属于学校。事实里没有的话，模型自己写出来就说明它在编校内剧情。
BAN_WORDS = (
    "教室", "晚自习", "早读", "班主任", "同桌", "课间", "上课铃", "宿舍",
    "食堂", "操场", "试卷", "月考", "点名", "值日", "课代表", "讲台",
)

_NUM_RE = re.compile(r"[0-9]+")
_FENCE = chr(96) * 3
_FENCE_RE = re.compile(re.escape(_FENCE) + r".*?" + re.escape(_FENCE), re.S)

#: 模型常见的「不干活」信号
_PROMPT_BAN = ("抱歉", "对不起", "无法", "作为AI", "作为一个", "语言模型", "我不能",
               "json", "JSON", "prompt", "system", "输出：", "句子：")

_PERIOD_LABEL = {
    "morning": "上午", "noon": "中午", "afternoon": "下午",
    "evening": "傍晚到晚上", "late": "夜里很晚了",
}


def _clamp01(value: Any, default: float = 0.5) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:
        return default
    return max(0.0, min(1.0, num))


def _meta(ev: Any) -> Mapping:
    meta = getattr(ev, "meta", None)
    return meta if isinstance(meta, Mapping) else {}


def _state_facts(state: Any) -> dict:
    needs = getattr(state, "needs", None)
    self_state = getattr(state, "self_state", None)
    tags = getattr(self_state, "tags", None)
    interests = []
    try:
        interests = [str(x[0]) for x in (self_state.top_interests(2) or [])] if self_state else []
    except Exception:  # noqa: BLE001
        interests = []
    return {
        "name": str(getattr(self_state, "nickname", "") or "她"),
        "fatigue": _clamp01(getattr(needs, "fatigue", 0.4)),
        "mood": _clamp01(getattr(needs, "mood", 0.5)),
        "stress": _clamp01(getattr(needs, "stress", 0.4)),
        "hunger": _clamp01(getattr(needs, "hunger", 0.3)),
        "sleep_debt": _clamp01(getattr(needs, "sleep_debt", 0.3)),
        "tags": [str(t) for t in tags][:6] if isinstance(tags, (list, tuple)) else [],
        "interests": [t for t in interests if t],
    }


_STAGE_LABEL = {"junior": "初中生", "senior": "高中生", "college": "大学生"}
_STAGE_NOTE = {
    "junior": "像初中生在家随手记一句，直白、有点孩子气，不装成熟，不写成读后感。",
    "senior": "像高中生回家歇口气时自己嘀咕一句，话不用说得漂亮，别端作文腔。",
    "college": "像大学生在家跟熟人发消息，可以懒散、自嘲，不堆文艺词，不写成校园宣传。",
}


def build_prompt(ev: Any, state: Any, *, at_text: str = "") -> str:
    """构造成一段短 prompt：事实 -> 她此刻的状态 -> 风格 -> 禁止 -> 输出。"""
    facts = _state_facts(state)
    meta = _meta(ev)
    action = str(meta.get("action") or getattr(ev, "text", "") or "").strip()
    period = _PERIOD_LABEL.get(str(meta.get("period") or ""), "")
    where = str(meta.get("place") or "家")
    trend = str(meta.get("trend") or "")

    lines = [
        "# 你是谁",
        "你是%s，一个中国%s，现在%s，在家里（%s）。" % (
            facts["name"], _STAGE_LABEL[resolve_stage(state, ev)],
            ("在" + period) if period else "在家", where),
        "",
        "# 刚刚发生的事（事实，不许改成别的事）",
        action or "（没什么特别的）",
        "",
        "# 她此刻的状态",
        "- 疲劳 %.2f，心情 %.2f，压力 %.2f，饿 %.2f，睡债 %.2f"
        % (facts["fatigue"], facts["mood"], facts["stress"], facts["hunger"], facts["sleep_debt"]),
    ]
    if facts["interests"]:
        lines.append("- 最近喜欢：%s" % "、".join(facts["interests"]))
    if facts["tags"]:
        lines.append("- 性格标签：%s" % "、".join(facts["tags"]))
    # 念头账给的上下文：这件事叫什么、做到哪了、为什么是它、接下来想干嘛。
    # 有了它，模型写出来的才是「接着弄那件事」，而不是又一句随手的日常。
    title = str(meta.get("title") or "")
    if title:
        progress = int(round(float(meta.get("progress") or 0.0) * 100))
        why = str(meta.get("why") or "")
        lines.append("- 这件事叫「%s」，现在做到 %d%%（%s）" % (title, progress, why or "她想弄"))
        if meta.get("completed"):
            lines.append("- 这一段刚好弄完了，她有点小得意")
        elif meta.get("interrupted"):
            lines.append("- 这一段被打断了，还差一点没弄完")
        next_action = str(meta.get("next_action") or "")
        if next_action:
            lines.append("- 她打算：%s" % next_action)
    if meta.get("gate"):
        lines.append("- 这一段是身体逼出来的（%s），语气别太亮" % str(meta.get("gate")))
    lines += [
        "",
        "# 写什么",
        "用第一人称写一到两句：她这会儿正在做什么、手上是什么、心里什么感觉。",
        "可以加屋子里的小动静（风扇、楼下的车声、水壶响），但不要写剧情转折。",
        "如果上面写了「这件事叫什么」，就接着写这一件，不要换成别的事。",
        "",
        "# 风格",
        "- " + _STAGE_NOTE[resolve_stage(state, ev)],
        "- 口语、短句，像自己跟自己说；先写眼前正在做的，感受最多带半句。",
        "- 只挑一两个动作或物件，不报流水账；不要空泛抒情，不升华，不用一句话总结人生或青春。",
        "- 不排比、不对偶，不用「不是……而是……」，少用破折号，不喊正能量口号。",
        "- 不用 emoji，不用网络烂梗，不用感叹号。",
        "- 总长 15 到 55 个字，一行。",
        "",
        "# 禁止",
        "- 她在家里，**不许**出现学校场景：教室、晚自习、早读、老师、同桌、食堂、宿舍、考试。",
        "- 不许新增人名、地名、具体数字和时间点。",
        "- 不许解释、不许分点、不许加引号、不许输出 JSON 或代码块。",
        "",
        "# 输出",
        "只输出那一两句话，不要换行，不要任何前缀。",
    ]
    if trend in ("tired", "low", "stress"):
        lines.insert(-3, "- 这条偏疲惫/低落，语气别太亮。")
    return "\n".join(lines)


def _clean(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    text = raw.replace("\ufeff", "").strip()
    if not text:
        return ""
    text = _FENCE_RE.sub(" ", text).strip()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) != 1:
        return ""
    text = lines[0]
    for left, right in (("“", "”"), ('"', '"'), ("「", "」")):
        if len(text) >= 4 and text.startswith(left) and text.endswith(right):
            text = text[len(left):-len(right)].strip()
    return text


def _accept(text: str, ev: Any) -> bool:
    if not text:
        return False
    if any(mark in text for mark in _PROMPT_BAN):
        return False
    if "{" in text or "}" in text or "\n" in text:
        return False
    if not (8 <= len(text) <= 90):
        return False
    action = str(_meta(ev).get("action") or getattr(ev, "text", "") or "")
    if any(word in text for word in BAN_WORDS) and not any(word in action for word in BAN_WORDS):
        return False
    # 数字：原句里没有的，就是编的
    if set(_NUM_RE.findall(text)) - set(_NUM_RE.findall(action)):
        return False
    return True


async def _call(fn: Any, timeout: float) -> str:
    """跑一次模型调用（零参闭包），同步/异步都接，超时就放弃。"""
    result = fn()
    if inspect.isawaitable(result):
        return await asyncio.wait_for(result, max(0.01, float(timeout)))
    return result


async def narrate(events: Sequence[Any], state: Any, generate: Any, *,
                  enabled: bool = True,
                  limit: int = 3,
                  timeout: float = 18.0,
                  task_name: str = "planner") -> List[str]:
    """把一批「自由时间」事件写成她自己的话。返回与输入等长的文本列表（"" = 没写）。

    只处理带 meta["narrate"] 的事件；其余位置返回空串，调用方保持原样。
    **永不抛异常**。
    """
    items = list(events or [])
    out: List[str] = [""] * len(items)
    if not items:
        return out
    if not enabled or not callable(generate):
        return out

    used = 0
    for index, ev in enumerate(items):
        if used >= max(0, int(limit)):
            break
        if not bool(_meta(ev).get("narrate")):
            continue
        try:
            prompt = build_prompt(ev, state)
        except Exception:  # noqa: BLE001 - 构造失败就跳过这条
            continue
        used += 1
        try:
            raw = await _call(lambda p=prompt: generate(p, task_name), timeout)
        except TypeError:
            # 宿主/测试给的通道只接受一个参数：退回单参调用
            try:
                raw = await _call(lambda p=prompt: generate(p), timeout)
            except Exception:  # noqa: BLE001
                continue
        except Exception:  # noqa: BLE001 - 超时/报错/额度用完都退回原句
            continue
        text = _clean(raw)
        if _accept(text, ev):
            out[index] = text
    return out


__all__ = ["narrate", "build_prompt", "BAN_WORDS"]
