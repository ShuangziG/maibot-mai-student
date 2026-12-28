# -*- coding: utf-8 -*-
"""外食时的一句商量：问推荐、等回复、催一次、到点自己定。

这里只管理一顿饭的对话状态和推荐结果；扣款、做饭和事件生成仍在 meals/physiology。
状态落在 state.evolution，重启后不会把已经问出口的话忘掉。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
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
UNANSWERED_NOTE_SECONDS = 600.0   # 超时自选后持续 10 分钟的定时器窗口：期间压住晚到的改菜建议

#: 超时就自己定、且对方始终没回应的 outcome（offer_not_confirmed/send_failed 是没问出口，delegated/推荐是对方回了）
UNANSWERED_TIMEOUT_OUTCOMES = ("waited_five_minutes_self_choice", "slot_ending_self_choice")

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
    """从宿主 hook 载荷里提取纯文本。

    宿主 `chat.receive.after_process` 的真实载荷（serialize_session_message）：
      - `processed_plain_text`：宿主处理完的纯文本，最可靠，优先认；
      - `raw_message`：**段列表** `[{"type": "text", "data": "叉烧饭"}, ...]`，
        其中 text 段的 `data` 是字符串本身；
      - 旧测试/适配器传的是字符串 `raw_message` 或顶层 `text`/`content`/`segments`，
        继续兼容，不回退。
    """
    if not isinstance(msg, dict):
        return ""
    for key in ("processed_plain_text", "raw_message", "text", "content"):
        value = msg.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    segments = msg.get("segments")
    if segments is None and isinstance(msg.get("raw_message"), (list, tuple)):
        segments = msg["raw_message"]
    parts = []
    for seg in segments or []:
        if isinstance(seg, str):
            parts.append(seg)
        elif isinstance(seg, dict):
            seg_type = str(seg.get("type") or "")
            data = seg.get("data")
            if isinstance(data, str) and data.strip() and (not seg_type or seg_type == "text"):
                # 宿主 text 段：{"type": "text", "data": "叉烧饭"}
                # 带类型标记的段只认 text，图片/表情等二进制段不混进文本
                parts.append(data)
                continue
            info = data if isinstance(data, dict) else seg
            value = info.get("text") or info.get("content")
            if isinstance(value, str):
                parts.append(value)
    return " ".join(parts).strip()


def _store_answer(state: Any, row: Dict[str, Any], parsed: tuple, now_ts: float) -> str:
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


def record_answer(state: Any, text: Any, now_ts: float) -> str:
    """只在有等待回答的问句时接推荐；返回 dish / delegate / none。"""
    row = pending(state)
    if row is None or row.get("status") != "asked":
        return "none"
    parsed = parse_recommendation(text)
    if not parsed:
        return "none"
    return _store_answer(state, row, parsed, now_ts)


# 明确不能吃 / 有毒有害 / 日常杂物的词组。只放完整词组，避免误伤「土豆丝」里的「土」这类正常食材。
_NONFOOD_WORDS = (
    "屎", "粪便", "大便", "小便", "尿液", "泥水", "泥巴", "水泥", "混凝土", "石灰",
    "玻璃", "毒药", "农药", "老鼠药", "蟑螂药", "杀虫剂", "消毒水", "漂白水", "洗洁精",
    "洗衣液", "洗发水", "沐浴露", "牙膏", "肥皂", "香皂", "电池", "电池液", "钉子",
    "螺丝", "铁钉", "刀片", "针管", "针头", "塑料", "泡沫", "橡胶", "轮胎", "粉笔",
    "油漆", "涂料", "颜料", "胶水", "502胶", "硫酸", "盐酸", "硝酸", "水银", "汞",
    "汽油", "柴油", "机油", "煤油", "酒精灯", "火柴", "烟头", "烟灰", "煤炭", "木炭",
    "作业", "试卷", "课本", "练习册", "书本", "草稿纸", "手机", "电脑", "平板", "耳机",
    "键盘", "鼠标", "充电器", "数据线", "砖头", "板砖", "枕头", "被子", "衣服", "裤子",
    "鞋子", "袜子", "帽子", "灯泡", "电线", "插头", "遥控器", "橡皮擦", "修正带",
)
_REJECT_WORDS = ("不吃", "别吃", "不想吃", "不要吃", "不要", "别要", "过敏", "忌口", "吐了", "恶心")
_QUESTION_WORDS = ("吗", "？", "?", "多少", "为什么", "怎么", "啥意思", "几点", "哪儿", "哪里")
_FOOD_HINT_WORDS = (
    "面", "饭", "粉", "粥", "汤", "饼", "饺", "包", "菜", "肉", "鱼", "鸡", "鸭", "鹅", "蛋",
    "煲", "锅", "串", "虾", "蟹", "丸", "牛", "羊", "猪", "奶茶", "咖啡", "汉堡", "薯条",
    "披萨", "寿司", "沙拉", "馄饨", "米线", "凉皮", "馒头", "花卷", "糕", "粽", "薯",
)
_CHAT_NOISE_WORDS = (
    "今天", "明天", "昨天", "学校", "作业", "老师", "同学", "考试", "上课", "上班", "下班",
    "天气", "好累", "困了", "很忙", "加班", "工资", "老板", "块钱",
)
_PREFIXES = ("那就吃", "那就来", "那就", "我想吃", "我要吃", "我想", "我要", "给我来份", "给我来个",
             "给我来", "给我点", "来个", "来份", "来碗", "点份", "点个", "吃点", "吃", "喝", "选")
_SUFFIXES = ("行不行", "好不好", "可以吗", "行吗", "好吗", "也行", "也可以", "吧", "呢", "好了", "就行", "啊", "呀", "啦")
_TASTE_TAILS = ("别放辣", "不放辣", "不要辣", "别加香菜", "不加香菜")
_CLAUSE_SPLIT_RE = re.compile(r"[，,。.!！?？;；\n]+")
_CLAUSE_NO_WORDS = ("不吃", "别吃", "别点", "别要", "不想吃", "不要吃", "不要", "过敏", "忌口", "讨厌")
_QUESTION_INFO_WORDS = ("多少", "为什么", "怎么", "啥意思", "几点", "哪儿", "哪里", "什么", "是啥")
_PROPOSAL_Q_SUFFIXES = ("可以吗", "行吗", "好吗")
# 校验 LLM 清洗后的菜名与原话有共同实字，防模型串台编造无关菜
_NAME_STOP_CHARS = frozenset("吃喝了来个份碗盘点就想要吧啊呀呢的的一好这那你我她他是有很挺更再还又也最挺点")


def _is_bare_question(s: str) -> bool:
    """裸疑问（排除「……可以吗/行吗/好吗」这类提议句）。"""
    if any(w in s for w in _QUESTION_INFO_WORDS):
        return True
    if "？" in s or "?" in s:
        return not any(s.endswith(suf) for suf in _PROPOSAL_Q_SUFFIXES + ("行不行", "好不好"))
    if "吗" in s:
        return not any(s.endswith(suf) for suf in _PROPOSAL_Q_SUFFIXES)
    return False


def _positive_candidate_text(text: Any) -> str:
    """拆小句，剔除否定/忌口/非食物/纯询问小句，只留正向推荐部分，避免「我不吃香菜，来个冒烤鸭」被整句误杀。"""
    kept = []
    for cl in _CLAUSE_SPLIT_RE.split(str(text or "")):
        c = cl.strip()
        if not c:
            continue
        if has_nonfood_word(c) or any(w in c for w in _CLAUSE_NO_WORDS):
            continue
        if _is_bare_question(c):
            continue
        for tail in _TASTE_TAILS:
            c = c.replace(tail, "")
        if c.strip("，,。.!！?？;；、 "):
            kept.append(c.strip())
    return "，".join(kept)


def _dish_related(raw_candidate: str, cleaned: str) -> bool:
    a = {ch for ch in str(raw_candidate or "") if ch not in _NAME_STOP_CHARS}
    b = {ch for ch in str(cleaned or "") if ch not in _NAME_STOP_CHARS}
    return bool(a and b and (a & b))


def has_nonfood_word(text: Any) -> bool:
    s = str(text or "")
    return any(w in s for w in _NONFOOD_WORDS)


def clean_dish_candidate(text: Any) -> str:
    s = re.sub(r"\s+", "", str(text or "")).strip("，,。.!！？?；;：:、~～-")
    for _ in range(3):
        for p in _PREFIXES:
            if s.startswith(p) and len(s) - len(p) >= 2:
                s = s[len(p):]
                break
        for suf in _SUFFIXES:
            if s.endswith(suf) and len(s) - len(suf) >= 2:
                s = s[:-len(suf)]
                break
        s = s.strip("，,。.!！？?；;：:、")
    return s


def _extract_json_obj(raw: Any) -> Optional[Dict[str, Any]]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    m = re.search(r"\{[^{}]*\}", raw, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _valid_dish_name(name: str) -> bool:
    return (2 <= len(name) <= 16 and not has_nonfood_word(name)
            and not any(w in name for w in _REJECT_WORDS + _CHAT_NOISE_WORDS))


async def parse_recommendation_smart(text: str, *, generate: Any = None,
                                    enabled: bool = False) -> Optional[tuple]:
    """给消息钩子用的唯一菜名审核入口：先按小句剔除否定/忌口/非食物/裸疑问句，词表命中与词表外共用同一粗筛，词表外交 LLM 判食物真伪。"""
    raw_full = re.sub(r"\s+", "", str(text or ""))
    if not (2 <= len(raw_full) <= 60):
        return None
    pos = _positive_candidate_text(raw_full)
    if not pos:
        return None
    basic = parse_recommendation(pos)
    if basic is not None:
        return basic
    raw = re.sub(r"\s+", "", pos)
    if not (2 <= len(raw) <= 24):
        return None
    candidate = clean_dish_candidate(raw)
    for tail in _TASTE_TAILS:
        if candidate.endswith(tail):
            candidate = candidate[:-len(tail)]
    if not _valid_dish_name(candidate) or _is_bare_question(candidate):
        return None

    if enabled and callable(generate):
        prompt = "\n".join([
            "她在吃饭前发消息问你：这一顿吃点什么好？下面是从她回复里提取出的候选词。",
            "请判断它是不是在推荐一个正常人类能吃/能喝的食物、菜品或饮料（包括奶茶、小吃、水果、家常菜、外卖名）。",
            "只有确认是可入口的食物或饮品才返回 ok=true；非食物、有毒有害物、整活恶搞物、闲聊话题词都不是食物。",
            "若 ok=true，把菜名清洗成简洁规范的菜名（去掉语气词和口味备注，保留主料和做法，最长16个字），且必须与候选词指同一种东西。",
            '只输出一行 JSON：{"ok": true, "dish": "菜名"} 或 {"ok": false}',
            "候选词：%s" % candidate,
        ])
        raw_out = None
        try:
            task = generate(prompt, "utils")
            if asyncio.iscoroutine(task) or asyncio.isfuture(task):
                raw_out = await asyncio.wait_for(task, timeout=8.0)
            else:
                raw_out = task
        except TypeError:
            try:
                raw_out = await asyncio.wait_for(generate(prompt), timeout=8.0)
            except Exception:  # noqa: BLE001
                raw_out = None
        except Exception:  # noqa: BLE001 - 超时或模型报错走本地规则兜底
            raw_out = None
        data = _extract_json_obj(raw_out)
        if data is not None and isinstance(data.get("ok"), bool):
            if not data["ok"]:
                return None
            cleaned = clean_dish_candidate(data.get("dish") or "")
            if _valid_dish_name(cleaned) and _dish_related(candidate, cleaned):
                mapped = parse_recommendation(cleaned)
                if mapped and mapped[0] == "dish":
                    return mapped
                return ("dish", cleaned)
            return None

    # LLM 关闭或调用失败时的严格本地兜底：只收短菜名状句子 + 食物特征字，宁漏不错收。
    if len(candidate) <= 12 and _valid_dish_name(candidate) and any(w in candidate for w in _FOOD_HINT_WORDS):
        mapped = parse_recommendation(candidate)
        if mapped and mapped[0] == "dish":
            return mapped
        return ("dish", candidate)
    return None


def record_dish_or_delegate(state: Any, parsed: Optional[tuple], now_ts: float) -> str:
    """把审核通过的推荐/委托写进当前 pending 和本顿 preference。"""
    row = pending(state)
    if row is None or row.get("status") != "asked" or not parsed:
        return "none"
    if parsed[0] == "dish" and not _valid_dish_name(str(parsed[1] or "")):
        return "none"
    return _store_answer(state, row, parsed, float(now_ts))


def finish(state: Any, meal_id: str, outcome: str,
           now_ts: Optional[float] = None) -> Optional[Dict[str, Any]]:
    box = _box(state, create=False)
    if not isinstance(box, dict):
        return None
    row = box.get("pending")
    if not isinstance(row, dict) or str(row.get("id")) != str(meal_id):
        return None
    box.pop("pending", None)
    last = {k: row.get(k) for k in ("id", "day", "slot_id", "meal", "dish", "stream", "asked_at", "decision")}
    last["outcome"] = str(outcome or "")
    try:
        last["finished_at"] = float(now_ts) if now_ts is not None else time.time()
    except (TypeError, ValueError, OverflowError):
        last["finished_at"] = time.time()
    box["last"] = last
    mark_handled(state, str(row.get("day") or ""), str(row.get("slot_id") or ""), outcome)
    return last


def set_self_choice_preference(state: Any, row: Dict[str, Any], now_ts: float,
                               source: str = "self_timeout") -> str:
    """超时没人回时，把日程计划菜（row["dish"]）写成「本人决定吃」的本顿偏好。

    作为 `preferred` 传给 `plan_meal` 优先兑现（菜单池可能按菜名映射到相近菜品）；
    来源标 `self_timeout` 不冒充用户推荐，结算后由 `note_settled_meal` 回写真实菜名。
    """
    box = _box(state, create=True)
    assert box is not None
    dish = str(row.get("dish") or "").strip()
    if not dish:
        return ""
    box["preference"] = {
        "day": row.get("day"), "slot_id": row.get("slot_id"),
        "meal": row.get("meal"), "dish": dish, "source": str(source or "self_timeout"),
        "at": float(now_ts),
    }
    return dish


def preferred_source_for(state: Any, slot: Any, day: Optional[str] = None) -> str:
    """当前 preference 的来源（user / self_timeout）；与 preferred_for 同一 day/slot 口径。"""
    box = _box(state, create=False)
    pref = box.get("preference") if isinstance(box, dict) else None
    if not isinstance(pref, dict):
        return ""
    actual_day = str(day or getattr(getattr(state, "meta", None), "last_tick", "") or "")[:10]
    if str(pref.get("day") or "") != actual_day:
        return ""
    if str(pref.get("slot_id") or "") != str(getattr(slot, "id", "") or ""):
        return ""
    return str(pref.get("source") or "user")


def note_settled_meal(state: Any, slot: Any, menu: str, day: Optional[str] = None) -> None:
    """结算完超时自选那顿后回写实际吃到的菜名，保证给 LLM 的 xxx 与真实结算完全一致。"""
    box = _box(state, create=False)
    last = box.get("last") if isinstance(box, dict) else None
    if not isinstance(last, dict) or str(last.get("outcome") or "") not in UNANSWERED_TIMEOUT_OUTCOMES:
        return
    actual_day = str(day or getattr(getattr(state, "meta", None), "last_tick", "") or "")[:10]
    if str(last.get("day") or "") != actual_day or str(last.get("slot_id") or "") != str(getattr(slot, "id", "") or ""):
        return
    if menu:
        last["actual_dish"] = str(menu)


def unanswered_note(state: Any, now_ts: float, *, stream_id: str = "") -> str:
    """超时未获回应已自动结算后，给 planner / replyer 注入的提示句（只在同一私聊流）。

    持续 10 分钟的定时器窗口（UNANSWERED_NOTE_SECONDS = 600）。她这一顿已经自己点了，
    所以窗口内即使对方晚回复也不撤销——防止 LLM 顺着晚到的菜名改口而她日程里已经吃完。
    模板固定：你刚询问了推荐吃什么，对方没有回应你，已经点了xxx，就按这个吃了。
    其中 xxx 取 note_settled_meal 回写的实际结算菜 actual_dish（兜底原日程计划菜 dish）。
    等待状态进行中、对方在超时前已回复（推荐 / 委托）均不返回。
    """
    box = _box(state, create=False)
    if not isinstance(box, dict):
        return ""
    ts = float(now_ts)

    last = box.get("last") if isinstance(box.get("last"), dict) else {}
    if str(last.get("outcome") or "") not in UNANSWERED_TIMEOUT_OUTCOMES:
        return ""
    src = str(last.get("stream") or "")
    if stream_id and src and str(stream_id) != src:
        return ""
    try:
        finished_at = float(last.get("finished_at") or 0.0)
    except (TypeError, ValueError, OverflowError):
        return ""
    age = ts - finished_at
    if finished_at <= 0.0 or age < 0.0 or age > UNANSWERED_NOTE_SECONDS:
        return ""
    dish = str(last.get("actual_dish") or last.get("dish") or "").strip()
    if not dish:
        return "（你刚询问了推荐吃什么，对方没有回应你，已经点了这顿，就按这个吃了。）"
    return "（你刚询问了推荐吃什么，对方没有回应你，已经点了%s，就按这个吃了。）" % dish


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
