# -*- coding: utf-8 -*-
"""找用户要零花钱、以及把用户的转账/红包真正收进钱包。

只认明确的「给你/转你/红包 + 金额」句式；纯数字或简短金额只有在刚开口要过钱时才算回应。
不读不写宿主钱包接口（宿主也没有），只改学生插件自己的 needs.money，并在 recent 里留一条生活事件。
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Any, Dict, Optional

try:
    from ..core.models import LifeEvent
except ImportError:  # pragma: no cover - 单测以插件根目录导入
    from core.models import LifeEvent

KEY = "money_flow"
MIN_GIFT = 1.0
MAX_GIFT = 2000.0
# 刚要过钱的回应窗口（小时）
ASK_REPLY_WINDOW_HOURS = 4.0

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_NUM_CORE = r"(?:[0-9]{1,5}(?:\.[0-9]{1,2})?|[零〇一二两三四五六七八九十百千]{1,8})"
# 防止「100万」「一个亿」「五十万」被截断成小额数字入账：金额后不能再紧跟数字/小数点/大单位汉字。
_NUM_GROUP = "(" + _NUM_CORE + r")(?![0-9.个零〇一二两三四五六七八九十百千万亿])"
# 疑问句、否定、反向要钱、非给她的钱款（手续费/抢红包/群里红包/工资到账）与改口句一律不判为给钱。
_BAD_GIFT_WORDS = (
    "吗", "么？", "？", "?", "多少", "为什么", "怎么", "够不够", "行不行", "好不好",
    "借我", "给我转", "转给我", "转给俺", "发给我", "给我发", "给我打", "打给我",
    "还我", "还钱", "还给我", "赔我", "别转", "别给", "别发", "不给你", "不转", "不发",
    "手续费", "抢到", "抢红包", "群里", "工资", "到账", "不，", "，不", "不对", "搞错", "算了",
)
_GIVE_PREFIX_RE = re.compile(
    r"(?:给你|转你|发你|塞你|塞给你|打赏你|送给你)(?:转|发|塞|送)?了?(?:点|些|一点|点儿)?[：:，,]?" + _NUM_GROUP)
_GIVE_SUFFIX_RE = re.compile(
    _NUM_GROUP + r"\s*(?:块|元|块钱|R|r)\s*(?:钱)?\s*(?:的红包)?(?:给你|转你|发你|塞你|收着|拿着)")
_PACKET_RE = re.compile(
    r"(?:红包|转账)[^0-9零〇一二两三四五六七八九十百千]{0,3}" + _NUM_GROUP)
_BARE_NUM_RE = re.compile(
    r"^(?:转|给)?" + _NUM_GROUP + r"(?:块|块钱|元|钱|点)?(?:吧|啦|呀)?$")
_KUAI_JIAO_RE = re.compile(r"^(?:块|元)\s*([0-9一二两三四五六七八九])(?:毛|角)")


def _cn_to_float(token: str) -> Optional[float]:
    s = str(token or "").strip()
    if not s:
        return None
    if re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", s):
        try:
            return float(s)
        except ValueError:
            return None
    if "." in s:
        whole, frac = s.split(".", 1)
        frac_val = sum(_CN_DIGITS.get(ch, 0) / (10 ** (i + 1)) for i, ch in enumerate(frac))
        base = _cn_int(whole)
        return round(base + frac_val, 2) if base is not None else None
    return float(_cn_int(s)) if _cn_int(s) is not None else None


def _cn_int(s: str) -> Optional[int]:
    if not s:
        return None
    if not re.fullmatch(r"[零〇一二两三四五六七八九十百千]+", s):
        return None
    units = {"十": 10, "百": 100, "千": 1000}
    # 口语简写尾数：「一百二」=120、「一千五」=1500（百/千后只跟单个数字且不带「零」）。
    if "零" not in s and "〇" not in s:
        last_pos = max(s.rfind("百"), s.rfind("千"))
        if last_pos >= 0 and last_pos + 2 == len(s) and s[last_pos + 1] in _CN_DIGITS:
            head_val = _cn_section(s[:last_pos + 1])
            if head_val is None:
                return None
            return head_val + _CN_DIGITS[s[last_pos + 1]] * (units[s[last_pos]] // 10)
    return _cn_section(s)


def _cn_section(s: str) -> Optional[int]:
    section = 0
    number = 0
    units = {"十": 10, "百": 100, "千": 1000}
    for ch in s:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
        elif ch in units:
            unit = units[ch]
            section += (number if number > 0 else 1) * unit
            number = 0
        else:
            return None
    total = section + number
    return total if total > 0 else None


def _amount_with_jiao(s: str, m: Any) -> Optional[float]:
    token = m.group(1)
    val = _cn_to_float(token)
    if val is None:
        return None
    # 口语「给你转20块5毛」：前缀正则只吃到数字，再从后面补角位。
    m2 = _KUAI_JIAO_RE.match(s[m.end():])
    if m2 and "块" not in m.group(0):
        ch = m2.group(1)
        jiao = int(ch) if ch.isdigit() else _CN_DIGITS.get(ch, 0)
        val = round(val + jiao / 10.0, 2)
    return val


def parse_gift_amount(text: Any, *, after_ask: bool = False) -> Optional[float]:
    """从用户消息里解析「给她多少钱」。认不出或不像送钱返回 None。"""
    s = re.sub(r"\s+", "", str(text or ""))
    if not s or len(s) > 80:
        return None
    if any(w in s for w in _BAD_GIFT_WORDS):
        return None
    token: Optional[str] = None
    amount: Optional[float] = None
    for pattern in (_GIVE_PREFIX_RE, _GIVE_SUFFIX_RE, _PACKET_RE):
        m = pattern.search(s)
        if m:
            token = m.group(1)
            amount = _amount_with_jiao(s, m)
            break
    is_bare = False
    if token is None and after_ask:
        m = _BARE_NUM_RE.match(s)
        if m:
            token = m.group(1)
            amount = _amount_with_jiao(s, m)
            is_bare = True
    if token is None or amount is None:
        return None
    # 回应窗口里随口回「6」「1」不当钱；裸数字至少 10 元起（写明「5块/5元」的仍按 1–2000 收）。
    if is_bare and amount < 10.0 and not any(u in s for u in ("块", "元", "钱")):
        return None
    if not (MIN_GIFT <= amount <= MAX_GIFT):
        return None
    return round(float(amount), 2)


def _box(state: Any, create: bool = True) -> Optional[Dict[str, Any]]:
    evo = getattr(state, "evolution", None)
    if not isinstance(evo, dict):
        return None
    box = evo.get(KEY)
    if not isinstance(box, dict) and create:
        box = {}
        evo[KEY] = box
    return box if isinstance(box, dict) else None


def should_ask(state: Any, now: datetime, *, threshold: float, cooldown_hours: float) -> bool:
    money = float(getattr(getattr(state, "needs", None), "money", 0.0) or 0.0)
    if money >= float(threshold):
        return False
    box = _box(state, create=False)
    last_ts = float((box or {}).get("last_ask_ts") or 0.0)
    if last_ts <= 0.0:
        return True
    return (now.timestamp() - last_ts) >= max(1.0, float(cooldown_hours)) * 3600.0


def mark_asked(state: Any, now: datetime) -> None:
    box = _box(state, create=True)
    if box is not None:
        box["last_ask_ts"] = now.timestamp()


def in_reply_window(state: Any, now_ts: float) -> bool:
    box = _box(state, create=False)
    last_ts = float((box or {}).get("last_ask_ts") or 0.0)
    if last_ts <= 0.0:
        return False
    return 0 <= (now_ts - last_ts) <= ASK_REPLY_WINDOW_HOURS * 3600.0


def _fingerprint(text: str, msg_id: str = "") -> str:
    mid = str(msg_id or "").strip()
    if mid:
        return "id:" + mid[:120]
    h = hashlib.sha1(re.sub(r"\s+", "", text).encode("utf-8")).hexdigest()[:16]
    return "tx:" + h


def is_duplicate(state: Any, text: str, now_ts: float, msg_id: str = "") -> bool:
    box = _box(state, create=False)
    if not isinstance(box, dict):
        return False
    fps = box.get("fps")
    if not isinstance(fps, dict):
        return False
    ts = float(fps.get(_fingerprint(text, msg_id)) or 0.0)
    if ts <= 0.0:
        return False
    window = 86400.0 if msg_id else 600.0
    return 0 <= (now_ts - ts) <= window


def apply_gift(state: Any, amount: float, now: datetime, text: str, msg_id: str = "",
               *, stream_id: str = "") -> Dict[str, Any]:
    """真的把钱加进 needs.money，记去重账本，并写一条不含食物标签的生活事件到 recent。"""
    box = _box(state, create=True)
    assert box is not None
    value = round(float(amount), 2)
    n = state.needs
    n.money = round(float(getattr(n, "money", 0.0) or 0.0) + value, 2)
    fps = box.get("fps")
    if not isinstance(fps, dict):
        fps = {}
        box["fps"] = fps
    # 清掉超过 24 小时的旧去重指纹，避免账本越攒越大。
    for k, ts in list(fps.items()):
        try:
            if now.timestamp() - float(ts) > 86400.0:
                fps.pop(k, None)
        except (TypeError, ValueError):
            fps.pop(k, None)
    fps[_fingerprint(text, msg_id)] = now.timestamp()
    if len(fps) > 200:
        for k, _ in sorted(fps.items(), key=lambda kv: float(kv[1]))[:len(fps) - 200]:
            fps.pop(k, None)
    box["last_receive_ts"] = now.timestamp()
    box["last_amount"] = value
    _record_gift_notice(box, value, now.timestamp(), stream_id)

    ev = LifeEvent(
        at=now.isoformat(timespec="seconds"),
        slot="money_gift",
        kind="生活",
        valence=0.45,
        text="收到了你转来的零花钱（%g 元）" % value,
        tags=["生活", "钱"],
        meta={"money_gift": value, "money_source": "user"},
        weight=0.8,
    )
    row = ev.to_dict()
    row["meta"] = dict(ev.meta)
    state.push_recent(row)
    return {"amount": value, "money": float(n.money), "row": row}


# 收到转账后不再由插件单独调 LLM 直发一句回话（会和宿主正常回复各说各的、显得刻意）。
# 改为把「已到账 xx 元」写进 replyer 的提示词，让模型自己在当轮回复里自然反应。
GIFT_NOTICE_WINDOW_SEC = 180.0


def _record_gift_notice(box: Dict[str, Any], amount: float, ts: float, stream_id: str) -> None:
    rows = box.get("gift_notices")
    if not isinstance(rows, list):
        rows = []
    rows.append({"amount": float(amount), "ts": float(ts),
                 "stream": str(stream_id or ""), "used": False})
    kept = []
    for r in rows:
        try:
            if ts - float(r.get("ts") or 0.0) <= 3600.0:
                kept.append(r)
        except (TypeError, ValueError):
            continue
    box["gift_notices"] = kept[-20:]


def _pending_gift_notices(state: Any, now_ts: float, stream_id: str) -> list:
    box = _box(state, create=False)
    if not box:
        return []
    rows = box.get("gift_notices")
    if not isinstance(rows, list):
        return []
    out = []
    for r in rows:
        if not isinstance(r, dict) or r.get("used"):
            continue
        try:
            age = now_ts - float(r.get("ts") or 0.0)
        except (TypeError, ValueError):
            continue
        if not (0.0 <= age <= GIFT_NOTICE_WINDOW_SEC):
            continue
        rs = str(r.get("stream") or "")
        if rs and stream_id and rs != stream_id:
            continue
        out.append(r)
    return out


def gift_notice_text(state: Any, now_ts: float, stream_id: str = "") -> str:
    """给 replyer 的「已到账」事实括号注；没有刚收到且未告知的转账时返回空串。"""
    rows = _pending_gift_notices(state, now_ts, stream_id)
    if not rows:
        return ""
    money_now = float(getattr(getattr(state, "needs", None), "money", 0.0) or 0.0)
    if len(rows) == 1:
        return "（已到账：支付宝收款 %g 元，现有余额为 %g 元）" % (float(rows[0]["amount"]), money_now)
    total = round(sum(float(r["amount"]) for r in rows), 2)
    return "（已到账：支付宝收款共 %g 元（%d 笔），现有余额为 %g 元）" % (total, len(rows), money_now)


def mark_gift_notices_used(state: Any, now_ts: float, stream_id: str = "") -> bool:
    """已成功拼进 replyer 提示词后销账，避免后面几句闲聊反复提这笔到账。"""
    box = _box(state, create=False)
    if not box:
        return False
    matched = {id(r) for r in _pending_gift_notices(state, now_ts, stream_id)}
    changed = False
    for r in box.get("gift_notices") or []:
        if isinstance(r, dict) and id(r) in matched and not r.get("used"):
            r["used"] = True
            changed = True
    return changed


def ask_fact_and_why(state: Any) -> tuple:
    money = float(getattr(getattr(state, "needs", None), "money", 0.0) or 0.0)
    fact = "口袋里零花钱快见底了（余额只剩 %.0f 块上下），想跟对方开口要点零花钱救急" % money
    why = "最近手头有点紧，买零食吃饭都得精打细算；跟在乎的人撒个娇要点零花钱，语气自然点，不道德绑架。"
    return fact, why


__all__ = [
    "KEY", "MIN_GIFT", "MAX_GIFT", "ASK_REPLY_WINDOW_HOURS",
    "parse_gift_amount", "should_ask", "mark_asked", "in_reply_window",
    "is_duplicate", "apply_gift", "ask_fact_and_why",
]
