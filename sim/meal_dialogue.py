# -*- coding: utf-8 -*-
"""外食时的一句商量：问推荐、等回复、催一次、到点自己定。

这里只管理一顿饭的对话状态和推荐结果；扣款、做饭和事件生成仍在 meals/physiology。
状态落在 state.evolution，重启后不会把已经问出口的话忘掉。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

try:
    from ..core.rng import rng_for
    from . import meals as meals_mod
except ImportError:  # pragma: no cover - 插件目录直接跑单测
    from core.rng import rng_for
    from sim import meals as meals_mod


KEY = "meal_dialogue"
ASK_WAIT_SECONDS = 300.0       # 问出口以后最多等五分钟
CONFIRM_WAIT_SECONDS = 120.0   # planner 排队但没说出口，不把生活无限挂住
NUDGE_MIN_SECONDS = 120
NUDGE_MAX_SECONDS = 180
HANDLED_KEEP = 24

NUDGE_LINES = (
    "还没想好吃啥呀？再不说我可自己拍板了。",
    "给点灵感呗，不然我闭眼点了啊。",
    "你倒是有空回我一下呀，我快饿得自己决定了。",
)

_DELEGATE_WORDS = (
    "随便", "你定", "你选", "你决定", "你挑", "你看着办", "看着办", "听你的",
    "你推荐", "你帮我推荐", "帮我推荐", "给个建议", "拿主意", "你拿主意",
    "都行", "都可以", "我无所谓", "不知道", "不晓得", "没想法", "没啥想法",
    "不想选", "懒得想", "你说了算",
)


def _box(state: Any, create: bool = True) -> Optional[Dict[str, Any]]:
    evo = getattr(state, "evolution", None)
    if not isinstance(evo, dict):
        return None
    box = evo.get(KEY)
    if not isinstance(box, dict):
        if not create:
            return None
        box = {}
        evo[KEY] = box
    return box


def pending(state: Any) -> Optional[Dict[str, Any]]:
    box = _box(state, create=False)
    row = box.get("pending") if isinstance(box, dict) else None
    return row if isinstance(row, dict) else None


def _key(day: str, slot_id: str) -> str:
    return "%s|%s" % (day, slot_id)


def is_handled(state: Any, day: str, slot_id: str) -> bool:
    box = _box(state, create=False)
    handled = box.get("handled") if isinstance(box, dict) else None
    return isinstance(handled, dict) and _key(day, slot_id) in handled


def mark_handled(state: Any, day: str, slot_id: str, reason: str = "") -> None:
    box = _box(state)
    if box is None:
        return
    handled = box.get("handled")
    if not isinstance(handled, dict):
        handled = {}
        box["handled"] = handled
    k = _key(str(day), str(slot_id))
    handled.pop(k, None)
    handled[k] = {"reason": str(reason or "")}
    while len(handled) > HANDLED_KEEP:
        handled.pop(next(iter(handled)))


def create_pending(state: Any, *, day: str, slot_id: str, meal: str, dish: str,
                   label: str, price: Any, now_ts: float, stream: str = "",
                   status: str = "queued", nudge_delay: Optional[int] = None) -> Dict[str, Any]:
    box = _box(state)
    assert box is not None
    seed = getattr(getattr(state, "meta", None), "seed", 0)
    if nudge_delay is None:
        r = rng_for(seed, day, slot_id, "meal-dialogue", "nudge")
        nudge_delay = r.randint(NUDGE_MIN_SECONDS, NUDGE_MAX_SECONDS)
    row: Dict[str, Any] = {
        "id": "%s|%s" % (day, slot_id),
        "day": str(day), "slot_id": str(slot_id), "meal": str(meal),
        "dish": str(dish), "label": str(label), "price": float(price or 0.0),
        "stream": str(stream), "status": str(status), "queued_at": float(now_ts),
        "asked_at": None, "deadline_at": None, "nudge_at": None,
        "nudge_delay": int(nudge_delay), "nudged": False, "task_id": "",
    }
    box["pending"] = row
    box.pop("preference", None)   # 新问题不带上一顿的旧推荐
    return row


def mark_queued(state: Any, meal_id: str, now_ts: float, *, stream: str = "",
                task_id: str = "") -> Optional[Dict[str, Any]]:
    row = pending(state)
    if row is None or str(row.get("id")) != str(meal_id):
        return None
    row["status"] = "queued"
    row["queued_at"] = float(now_ts)
    if stream:
        row["stream"] = str(stream)
    row["task_id"] = str(task_id or "")
    return row


def mark_asked(state: Any, meal_id: str, asked_ts: float) -> Optional[Dict[str, Any]]:
    """planner 确认发送或直发成功才计为问出口；催和五分钟都从这一刻算。"""
    row = pending(state)
    if row is None or str(row.get("id")) != str(meal_id):
        return None
    if row.get("status") == "asked":
        return row
    at = float(asked_ts)
    row["status"] = "asked"
    row["asked_at"] = at
    row["deadline_at"] = at + ASK_WAIT_SECONDS
    row["nudge_at"] = at + float(row.get("nudge_delay") or NUDGE_MIN_SECONDS)
    row["nudged"] = False
    return row


def due_nudge(row: Dict[str, Any], now_ts: float) -> bool:
    if not isinstance(row, dict) or row.get("status") != "asked" or row.get("nudged"):
        return False
    if row.get("decision"):
        return False
    try:
        return float(row.get("nudge_at") or 0.0) <= now_ts < float(row.get("deadline_at") or 0.0)
    except (TypeError, ValueError):
        return False


def mark_nudged(state: Any, meal_id: str, now_ts: float) -> bool:
    row = pending(state)
    if row is None or str(row.get("id")) != str(meal_id):
        return False
    row["nudged"] = True
    row["nudged_at"] = float(now_ts)
    return True


def nudge_line(state: Any, row: Dict[str, Any]) -> str:
    r = rng_for(getattr(getattr(state, "meta", None), "seed", 0), row.get("day"), row.get("slot_id"), "meal-dialogue", "nudge-line")
    return r.choice(NUDGE_LINES)


def parse_recommendation(text: Any) -> Optional[tuple]:
    """先认具体菜（否定句交给 meals）；没有菜再看是不是把选择交还给她。"""
    clean = str(text or "").strip()
    if not clean:
        return None
    try:
        dish = meals_mod.dish_for_text(clean)
    except Exception:  # noqa: BLE001
        dish = None
    if dish:
        return ("dish", str(dish))
    # 否定式“不用你管/别问啦”不算委托；只认口语里把这一顿交出来。
    if any(word in clean for word in ("不用你", "别问", "不要你")):
        return None
    if any(word in clean for word in _DELEGATE_WORDS):
        return ("delegate", None)
    return None


def message_text(msg: Any) -> str:
    if not isinstance(msg, dict):
        return ""
    for key in ("raw_message", "text", "content"):
        value = msg.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    parts = []
    for seg in msg.get("segments") or []:
        if isinstance(seg, str):
            parts.append(seg)
        elif isinstance(seg, dict):
            data = seg.get("data") if isinstance(seg.get("data"), dict) else seg
            value = data.get("text") or data.get("content")
            if isinstance(value, str):
                parts.append(value)
    return " ".join(parts).strip()


def record_answer(state: Any, text: Any, now_ts: float) -> str:
    """只在有等待回答的问句时接推荐；返回 dish / delegate / none。"""
    row = pending(state)
    if row is None or row.get("status") != "asked":
        return "none"
    parsed = parse_recommendation(text)
    if not parsed:
        return "none"
    box = _box(state)
    assert box is not None
    kind, dish = parsed
    if kind == "dish":
        row["decision"] = dish
        row["decision_at"] = float(now_ts)
        box["preference"] = {"day": row["day"], "slot_id": row["slot_id"],
                              "meal": row["meal"], "dish": dish, "source": "user",
                              "at": float(now_ts)}
        return "dish"
    row["decision"] = "self"
    row["decision_at"] = float(now_ts)
    pref = box.get("preference")
    if isinstance(pref, dict) and pref.get("slot_id") == row.get("slot_id") and pref.get("day") == row.get("day"):
        box.pop("preference", None)
    return "delegate"


def finish(state: Any, meal_id: str, outcome: str) -> Optional[Dict[str, Any]]:
    box = _box(state, create=False)
    if not isinstance(box, dict):
        return None
    row = box.get("pending")
    if not isinstance(row, dict) or str(row.get("id")) != str(meal_id):
        return None
    box.pop("pending", None)
    last = {k: row.get(k) for k in ("id", "day", "slot_id", "meal", "dish", "stream", "asked_at", "decision")}
    last["outcome"] = str(outcome or "")
    box["last"] = last
    mark_handled(state, str(row.get("day") or ""), str(row.get("slot_id") or ""), outcome)
    return last


def preferred_for(state: Any, slot: Any, day: Optional[str] = None) -> str:
    """这一餐是否有对方明确给的推荐；只取不删（结算读取多次也一致）。"""
    box = _box(state, create=False)
    pref = box.get("preference") if isinstance(box, dict) else None
    if not isinstance(pref, dict):
        return ""
    actual_day = str(day or getattr(getattr(state, "meta", None), "last_tick", "") or "")[:10]
    if str(pref.get("day") or "") != actual_day:
        return ""
    if str(pref.get("slot_id") or "") != str(getattr(slot, "id", "") or ""):
        return ""
    return str(pref.get("dish") or "")


def consume_preference(state: Any, slot: Any, day: Optional[str] = None) -> None:
    box = _box(state, create=False)
    if not isinstance(box, dict) or not isinstance(box.get("preference"), dict):
        return
    if preferred_for(state, slot, day):
        box.pop("preference", None)


def build_invitation(state: Any, row: Dict[str, Any]) -> tuple:
    """返回（想说的话，为什么想说）；只描述打算外出换口味，不提前编好菜。"""
    label = str(row.get("label") or "这一顿")
    if label == "这一顿":
        label = "等下"
    fact = "%s想去校外换换口味，有啥好推荐的？" % label
    why = "%s想出去吃但拿不定主意，愿意问问对方想吃啥，听完再决定" % label
    return fact, why


def clear_runtime(state: Any) -> None:
    """重开一局用；旧档被移到 archive 后新 state 本来就没有状态。"""
    box = _box(state, create=False)
    if isinstance(box, dict):
        box.clear()
