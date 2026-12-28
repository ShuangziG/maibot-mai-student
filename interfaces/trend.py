# -*- coding: utf-8 -*-
"""趋势信号：把「她此刻在干嘛、状态如何」递给宿主的 planner / replyer。

定位（和话料板同款，但素材来源是学生侧自己的生活时间线）：
- 不替 planner 决定说什么，只给趋势——怎么接、要不要接，宿主自己判断；
- 注入按话料板的 Hook 契约走：planner.before_request 往 system 项追加，
  replyer.before_request 往 extra_prompt 追加，整体回传 payload；
- 主动说话也改走 ctx.maisaka.proactive.trigger（本模块只备文案与
  流识别；触发动作在 plugin.py 里）。

文案口径：全是事实陈述，不带建议动词。planner 拿到的是「她现在这样」，
不是「你去聊这个」。
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Dict, List, Tuple

HOOK_PLANNER = "maisaka.planner.before_request"
HOOK_REPLYER = "maisaka.replyer.before_request"
HOOK_REPLYER_DONE = "maisaka.replyer.after_response"


# ---------------------------------------------------------------- 流识别

def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    try:
        return str(value).strip()
    except Exception:  # noqa: BLE001
        return ""


def describe_stream(**kwargs: Any) -> str:
    """从钩子载荷里拿流标识。拿不到就空串（空串 = 不注入）。"""
    for key in ("session_id", "stream_id", "chat_id", "conversation_id"):
        value = _text(kwargs.get(key))
        if value:
            return value
    user_id = _text(kwargs.get("user_id"))
    group_id = _text(kwargs.get("group_id"))
    if group_id:
        return "group:%s" % group_id
    if user_id:
        return "private:%s" % user_id
    return ""


# ---------------------------------------------------------------- 注入工具

def _text_of(item: Dict[str, Any]) -> str:
    parts = item.get("parts")
    if not isinstance(parts, list):
        return ""
    out: List[str] = []
    for part in parts:
        if isinstance(part, dict) and part.get("type") == "text":
            out.append(str(part.get("text") or ""))
    return "".join(out)


def _set_text(item: Dict[str, Any], text: str) -> None:
    parts = item.get("parts")
    if not isinstance(parts, list) or not parts:
        item["parts"] = [{"type": "text", "text": text}]
        return
    first = parts[0]
    if isinstance(first, dict) and first.get("type") == "text":
        first["text"] = text
        item["parts"] = [first]
        return
    item["parts"] = [{"type": "text", "text": text}]


def append_to_system(items: Any, text: str) -> Tuple[Any, bool]:
    """把 text 追加到 system 项末尾。返回 (新的 items, 是否成功)。"""
    if not isinstance(items, list) or not items or not text:
        return items, False
    for index in range(len(items) - 1, -1, -1):
        item = items[index]
        if not isinstance(item, dict):
            continue
        if item.get("item_type") != "SystemMessageItem":
            continue
        current = _text_of(item)
        _set_text(item, (current + "\n\n" + text) if current else text)
        return items, True
    template = items[0] if isinstance(items[0], dict) else None
    meta = dict(template.get("meta") or {}) if template else {}
    meta["item_id"] = uuid.uuid4().hex
    meta["timestamp"] = datetime.now().isoformat()
    meta.pop("logical_turn_id", None)
    items.append({
        "item_type": "SystemMessageItem",
        "meta": meta,
        "parts": [{"type": "text", "text": text}],
    })
    return items, True


def append_extra_prompt(payload: Dict[str, Any], text: str) -> bool:
    """回复侧兜底：把话追加进 extra_prompt。"""
    if not text:
        return False
    current = payload.get("extra_prompt")
    if isinstance(current, str) and current.strip():
        payload["extra_prompt"] = current.rstrip() + "\n\n" + text
    else:
        payload["extra_prompt"] = text
    return True


# ---------------------------------------------------------------- 趋势文案

def _state_phrases(needs: Dict[str, Any]) -> List[str]:
    """把 needs 数值翻成几条口语化的事实。空列表 = 状态平平/不知道，不用提。"""
    out: List[str] = []
    if not needs:
        return out
    mood = float(needs.get("mood") or 0.0)
    fatigue = float(needs.get("fatigue") or 0.0)
    stress = float(needs.get("stress") or 0.0)
    sleep_debt = float(needs.get("sleep_debt") or 0.0)
    hunger = float(needs.get("hunger") or 0.0)
    health = float(needs.get("health") or 1.0)
    if mood >= 0.65:
        out.append("心情不错")
    elif mood <= 0.35:
        out.append("心情有点低")
    if fatigue >= 0.75:
        out.append("挺累的")
    elif fatigue >= 0.55:
        out.append("有点累")
    if stress >= 0.6:
        out.append("压力不小")
    if sleep_debt >= 0.7:
        out.append("缺觉")
    if hunger >= 0.6:
        out.append("有点饿")
    if health < 0.5:
        out.append("身体不太舒服")
    return out


def _slot_phrase(now_view: Dict[str, Any]) -> str:
    """此刻在干嘛。拿不到就空串。"""
    if not isinstance(now_view, dict) or not now_view:
        return ""
    wake = now_view.get("wake")
    if isinstance(wake, dict) and wake.get("active"):
        return _text(wake.get("phrase")) or "刚被私聊消息吵醒，暂时醒着"
    name = _text(now_view.get("slot_name"))
    kind = _text(now_view.get("kind"))
    subject = _text(now_view.get("subject"))
    if kind == "class":
        subject = subject or "课"
        if subject.endswith("课"):
            return "在上%s" % subject
        return "在上%s课" % subject
    if kind == "exam":
        return "在考试"
    if kind == "sleep":
        return "在睡觉"
    if kind == "meal":
        return "在吃%s" % (name or "饭")
    if name:
        return "在%s" % name
    if kind:
        return "在%s" % kind
    return ""


def _latest_phrase(events: Any) -> str:
    """今天最近一条事件。events 是快照里已按新到旧排好的行。"""
    if not isinstance(events, list) or not events:
        return ""
    row = events[0]
    if not isinstance(row, dict):
        return ""
    text = _text(row.get("text"))
    return text[:40]


# 唤醒窗口里的分期口径：浅睡轻（还有点迷糊但能正常回）、深睡沉、REM 懵。
# 事实部分来自 wake.as_dict 的分期 summary；「按她的脾气」把力度留给人设，插件不写死台词。
WAKE_REPLYER_NOTES: Dict[str, str] = {
    "light": "（她刚被消息吵醒，还有点迷糊，缓一下就能正常聊，回答基本正常。）",
    "deep": (
        "（她睡着时被消息吵醒了，还没缓过来：刚从深睡被吵醒，整个人发沉，有点不情愿。"
        "这轮回复带着没睡醒的劲儿，句子短、慢半拍。对方说的是正事就正常接；"
        "纯废话或没事找事，可以按她的脾气把起床气露出来。别硬转话题。）"
    ),
    "rem": (
        "（她睡着时被消息吵醒了，梦被打断，脑子有点乱：刚被吵醒，说话可能颠三倒四，"
        "回过神来才正常。对方说的是正事就正常接；纯废话可以有点起床气。别硬转话题。）"
    ),
    "unknown": "（她睡着时被消息吵醒了，还有点迷糊。别硬转话题。）",
}


def trend_texts(now_view: Dict[str, Any], needs: Dict[str, Any],
                today_events: Any) -> Tuple[str, str]:
    """趋势提示。返回 (planner 侧, replyer 侧)。

    两侧都是纯事实：她此刻的时段、状态、刚发生的事。没有任何「建议去聊×」
    的句式——趋势归趋势，接不接、怎么接是 planner 的事。
    唯一例外是唤醒窗口：被消息吵醒时单独出分期口径，replyer 侧带表达层要求
    （没睡醒的劲儿、看对方说什么决定语气），事实仍只来自 wake.as_dict。
    """
    # 唤醒窗口激活：不走通用「时段」行，按分期出吵醒文案。
    wake = now_view.get("wake") if isinstance(now_view, dict) else None
    if isinstance(wake, dict) and wake.get("active"):
        stage = _text(wake.get("stage"))
        summary = _text(wake.get("summary")) or "刚被消息吵醒，还有点迷糊"
        states = _state_phrases(needs if isinstance(needs, dict) else {})
        latest = _latest_phrase(today_events)
        lines: List[str] = [
            "刚才在睡觉，被消息吵醒了：%s。这几分钟是半醒状态，不是自然醒。" % summary
        ]
        if states:
            lines.append("状态：%s" % "，".join(states))
        if latest:
            lines.append("刚才：%s" % latest)
        planner_text = (
            "【她此刻】（来自麦麦生活-可能是学生，以下只是她的现状趋势，"
            "供你判断，不是话题指派，不要硬转到这些内容上）\n" + "\n".join(lines)
        )
        return planner_text, WAKE_REPLYER_NOTES.get(stage, WAKE_REPLYER_NOTES["unknown"])
    slot = _slot_phrase(now_view)
    states = _state_phrases(needs if isinstance(needs, dict) else {})
    latest = _latest_phrase(today_events)

    lines: List[str] = []
    if slot:
        lines.append("时段：%s" % slot)
    if states:
        lines.append("状态：%s" % "，".join(states))
    if latest:
        lines.append("刚才：%s" % latest)
    stuff_note = _text(now_view.get("stuff_note")) if isinstance(now_view, dict) else ""
    if stuff_note:
        lines.append("手边：%s" % stuff_note[:110])
    wardrobe_note = _text(now_view.get("wardrobe_note")) if isinstance(now_view, dict) else ""
    if wardrobe_note:
        lines.append("穿着：%s" % wardrobe_note[:50])
    if not lines:
        return "", ""
    body = "\n".join(lines)
    planner_text = (
        "【她此刻】（来自麦麦生活-可能是学生，以下只是她的现状趋势，"
        "供你判断，不是话题指派，不要硬转到这些内容上）\n" + body
    )
    replyer_text = "（她此刻：%s。顺势即可，别硬转话题。）" % "，".join(
        p.split("：", 1)[-1] for p in lines
    )
    return planner_text, replyer_text


def trigger_reason(why: str, fact: str) -> str:
    """主动说话触发时递给 planner 的 reason：趋势句式，不是指令。"""
    why = _text(why) or "她这边有点想说的事"
    fact = _text(fact)
    head = "%s（%s）" % (fact, why) if fact else why
    return "%s。这只是她此刻的趋势，说不说、怎么说由你判断。" % head
