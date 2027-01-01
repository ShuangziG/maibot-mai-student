# -*- coding: utf-8 -*-
"""麦麦身体（maibot-body-emulator）v1.5.0 桥接层：体感读入 / needs 归一化 / 四类写入。

为什么重写（旧版只认 get_state）：

- v1.5.0 把「她此刻什么感觉」收进一个只读接口 body_sensation：八项体感
  + words（中文分档词）+ raw（原始值）+ ill（是否生病）+ period（是否生理期）。
  旧版从 get_state 的数字里自己猜，猜出两个真错：
    1) 拿 raw.health 判断「有没有病」—— 普通感冒期间 health 照样是 100，
       于是「她发着烧」和「她好得很」在旧代码里读出来是同一个值；
    2) 拿 mood_valence（τ≈20 分钟的瞬时情绪）当心境 —— 一句夸奖就能把它顶满，
       第二天早上又自己散回 0，长期底色完全读不出来。
- 写入面从 log_meal / log_drink / adjust_mood 扩到 apply_emotion / log_exercise，
  并且多了两件旧版没有的语义：request_id 幂等、accepted=false 是**否决**。

三条硬约束（本模块存在的理由）：

1. **不抛异常**。跨进程 RPC 会超时、插件会被卸载、字段会改名；宿主每 5 分钟
   轮询一次，这条路径上一个异常就是一行 traceback。
   所有失败都返回结构，调用方按 available / None / 回执里的 ok 降级。
2. **读回来的量少一个是一个**。身体没给某一项就不放进返回值，让本地影子模型
   继续管它 —— 「身体没这个数」不等于「这个数是 0」。
3. **accepted=false 不重试**。否决原因在 refused 里，照它叙述就行；同一件事
   连发三次只会被连续否决，还把日志刷成噪音。

只依赖注入的 ctx（有 ctx.api.list / ctx.api.call 即可），不 import 宿主 SDK，
所以能脱离 MaiBot 单测。
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

BODY_ID = "maibot-body-emulator"

#: 探测时依次尝试的插件 id 写法。宿主对本地插件与市场插件的注册前缀不同，
#: 实测 list 列不出身体、但日志里它确实在跑，所以只能靠「真调通」判定。
_ID_CANDIDATES = (BODY_ID, "local." + BODY_ID, "plugin." + BODY_ID)

#: 写入时自报的 source，身体那边的审计字段（便于在它日志里认出是谁写的）
SOURCE = "maibot-mai-student"

#: 单次 RPC 的等待上限。宿主自己的超时比这个宽，这里先断，免得拖住一整轮结算。
#: 单次 RPC 超时（秒）。3 秒太紧：身体在启动/推进仿真时一次调用能拖到 5 秒以上，
#: 实测就是这么超时的（link.json 里 TimeoutError）。8 秒足够，且失败也只是回退影子模型。
RPC_TIMEOUT = 8.0

#: 探测结果的缓存时长。插件可能晚于我们加载，所以失败也要隔一阵重试，不能一次定终身。
PROBE_TTL = 60.0

#: 本地幂等表的容量。身体自己的幂等表在它重启后清空，我们这份能多挡一层；
#: 但它同样在内存里，重启会丢 —— 记下这条，别把它当账本。
SENT_LIMIT = 256

#: 探测时认得的接口名（任意一个出现就算身体在线）
#: 判定「真的调到了这个接口」的特征字段（用来识别空壳回执）
_SIGNATURE_KEYS: Dict[str, tuple] = {
    "body_sensation": ("energy", "satiety", "stress", "words", "raw", "ill", "period"),
    "get_state": ("energy", "hunger", "stress", "health"),
}

KNOWN_APIS = frozenset({
    "body_sensation", "get_state", "log_meal", "log_drink", "log_exercise",
    "apply_emotion", "adjust_mood", "wake_by_message",
})

#: 五个写入种类（合同里的规范名）。log_medication 是吃药接口：
#: 学生侧只报「到点吃了什么药 / 停药」，药物对疾病的影响由身体自己算。
OP_EMOTION = "apply_emotion"
OP_EXERCISE = "log_exercise"
OP_MEAL = "log_meal"
OP_DRINK = "log_drink"
OP_MEDICATION = "log_medication"
#: 开药申请：学生侧只报症状与严重度，身体决定后经学生侧的 set_medication
#: 回传医嘱。这是一条「请求」而不是「记账」，身体有权不开。
OP_REQUEST_MEDICATION = "request_medication"
OPS = (OP_EMOTION, OP_EXERCISE, OP_MEAL, OP_DRINK, OP_MEDICATION,
       OP_REQUEST_MEDICATION)

#: 分派别名 -> 规范名。旧调用方（sim/physiology.plan_writeback）发的是
#: kind="meal"/"mood" 与 op="log_meal"/"adjust_mood"，这里一并接住：
#: adjust_mood 是 apply_emotion 的前身，同为增量语义，落到新接口只是换名字，
#: 顺带白拿 request_id 幂等。
_OP_ALIAS: Dict[str, str] = {
    "apply_emotion": OP_EMOTION, "emotion": OP_EMOTION, "mood": OP_EMOTION,
    "adjust_mood": OP_EMOTION, "emotion_delta": OP_EMOTION,
    "log_exercise": OP_EXERCISE, "exercise": OP_EXERCISE, "sport": OP_EXERCISE,
    "log_meal": OP_MEAL, "meal": OP_MEAL, "eat": OP_MEAL,
    "log_drink": OP_DRINK, "drink": OP_DRINK, "water": OP_DRINK,
    "log_medication": OP_MEDICATION, "medication": OP_MEDICATION,
    "medicine": OP_MEDICATION, "med": OP_MEDICATION,
    "request_medication": OP_REQUEST_MEDICATION, "medication_request": OP_REQUEST_MEDICATION,
    "ask_medication": OP_REQUEST_MEDICATION, "prescribe": OP_REQUEST_MEDICATION,
}

#: 派生 request_id 时按固定顺序取的内容字段：同一份内容必然得到同一个键，
#: 于是「重放同一条动作」不会在身体里生效两次。
_ID_FIELDS: Dict[str, Tuple[str, ...]] = {
    OP_EMOTION: ("valence", "intensity", "stress_delta", "depression_delta",
                 "tone_delta", "label", "reason"),
    OP_EXERCISE: ("exercise", "name", "label", "minutes", "note"),
    OP_MEAL: ("items", "note", "portion", "meal_kind"),
    OP_DRINK: ("items", "note", "portion"),
    OP_MEDICATION: ("items", "stopped", "note"),
    OP_REQUEST_MEDICATION: ("severity", "scene", "note"),
}

#: 回执里留哪几个字段（原样回执太大，身体给的 state 字典一趟就有十几个键）
_DIGEST: Dict[str, Tuple[str, ...]] = {
    OP_EMOTION: ("applied", "ignored", "state"),
    OP_EXERCISE: ("style", "minutes", "refused", "state"),
    OP_MEAL: ("accepted", "rejected", "totals", "delta"),
    OP_DRINK: ("accepted", "unknown", "volume_ml", "glucose_delta"),
    OP_MEDICATION: ("accepted", "rejected", "state"),
    OP_REQUEST_MEDICATION: ("accepted", "refused", "state"),
}

#: 身体 log_meal 只认这三种 kind，其余会被它自己纠正成 meal
_MEAL_KINDS = frozenset({"meal", "snack", "drink"})

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- 小工具

def _as_bool(value: Any) -> Optional[bool]:
    """把「室内外」判成布尔。认不出来就返回 None —— 绝不默认成室内。

    身体那边只认真布尔与 1/0；字符串 "indoor" 会被拒（回 ok:false）。
    所以这一层必须自己判死，判不出来就别发，宁可不声明也不瞎声明。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(int(value))
    text = str(value or "").strip().lower()
    if text in ("indoor", "in", "1", "true", "室内", "屋里", "教室", "宿舍", "食堂"):
        return True
    if text in ("outdoor", "out", "0", "false", "室外", "户外", "操场"):
        return False
    return None


def _num(src: Any, key: str) -> Optional[float]:
    """取一个数值。bool 不算数：Python 里 True 是 1，会把「有没有病」抄成数字。"""
    if not isinstance(src, dict):
        return None
    value = src.get(key)
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out or out in (float("inf"), float("-inf")):
        # NaN / inf 会一路穿过 min/max 钳位（NaN 被钳成上界），必须在这里挡掉
        return None
    return out


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _brief(value: Any, limit: int = 40) -> str:
    """把任意内容压成一小段稳定文本，用于派生幂等键。"""
    if isinstance(value, dict):
        text = ",".join("%s=%s" % (k, value[k]) for k in sorted(value, key=str))
    elif isinstance(value, (list, tuple)):
        parts: List[str] = []
        for item in value:
            parts.append(_brief(item, 20) if isinstance(item, dict) else str(item))
        text = ",".join(parts)
    else:
        text = str(value)
    text = text.strip().replace("\n", " ").replace("\r", " ")
    return text[:limit]


def _failed(raw: Any) -> str:
    """失败原因（空串＝成功）。

    两种失败藏在两个不同字段里，别只认一个：
      - success=false 是**宿主层**的回执（能力没声明、插件没加载、RPC 崩了）；
      - ok=false 是**身体自己**的回执（还没就绪、记账时没有可认的食材）。
    """
    if not isinstance(raw, dict):
        return "返回不是字典"
    if raw.get("success") is False:
        return str(raw.get("error") or raw.get("message") or "宿主返回 success=false")
    if raw.get("ok") is False:
        return str(raw.get("error") or "身体返回 ok=false")
    return ""


def _digest(op: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    keep = _DIGEST.get(op, ())
    return {k: raw[k] for k in keep if k in raw}


def _items_of(value: Any) -> Any:
    """把 items 归一成身体认的三种写法之一：list[dict] / list[str] / "a,b"。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return [{"label": str(k), "amount_g": v} for k, v in value.items()]
    if isinstance(value, (list, tuple)):
        out: List[Any] = []
        for item in value:
            if isinstance(item, str):
                out.append(item)
                continue
            if not isinstance(item, dict):
                continue
            label = item.get("label") or item.get("key") or item.get("name") or item.get("token")
            if not label:
                continue
            entry: Dict[str, Any] = {"label": str(label)}
            amount = _num(item, "amount_g")
            if amount is None:
                amount = _num(item, "grams")
            if amount is not None:
                entry["amount_g"] = amount
            out.append(entry)
        return out
    return ""


def _text_of(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ",".join(str(x) for x in value)
    return str(value)


# ---------------------------------------------------------------- 桥

class BodyBridge:
    """鸭子类型桥：available / sensation() / read() / write(actions)。

    physiology 只认 available / read / write 三个成员，所以没有身体时可以用
    NullBridge 顶替；sensation() 是 v1.5.0 新增的「原样读」，只给叙事层用。
    """

    def __init__(self, ctx: Any = None, *, body_id: str = BODY_ID,
                 source: str = SOURCE, timeout: float = RPC_TIMEOUT,
                 probe_ttl: float = PROBE_TTL, clock: Any = None) -> None:
        self._ctx = ctx
        self._body_id = body_id
        self._probe_notes: List[str] = []
        self._source = source
        self._timeout = float(timeout)
        self._probe_ttl = float(probe_ttl)
        self._clock = clock or time.monotonic
        self._available = False
        self._probed_at = 0.0
        self._read_api = ""       # 探测出来的读接口：body_sensation 或 get_state
        #: request_id -> 已发出的回执（只放「拿到过真实答复」的，传输失败不进）
        self._sent: Dict[str, Dict[str, Any]] = {}
        self.last_error: str = ""

    # ---------------------------------------------------------------- 探测

    @property
    def available(self) -> bool:
        return self._available

    @property
    def body_id(self) -> str:
        return self._body_id

    async def probe(self, *, force: bool = False) -> bool:
        """探测身体插件是否加载。

        用 ctx.api.list 而不是「试调一次」：list 不触发对方的仿真步骤，也不会
        因为它「尚未就绪」误判成不在线。结果缓存 PROBE_TTL 秒 —— 插件可能比
        我们晚加载；force=True 跳过缓存（重连、改配置后用）。
        """
        if self._ctx is None:
            self.last_error = "没有宿主上下文"
            self._available = False
            return False
        now = self._clock()
        # 只缓存「成功」：★负结果不缓存★。
        # 踩过的坑：我们比身体先加载，on_load 那次探测必然失败；如果连失败也缓存
        # 60 秒，面板就要顶着「影子模型」整整一分钟才纠正——实测就是这么来的。
        if (not force and self._available and self._probed_at
                and (now - self._probed_at) < self._probe_ttl):
            return self._available

        api = getattr(self._ctx, "api", None)
        lister = getattr(api, "list", None)
        if not callable(lister):
            self.last_error = "宿主没有 api.list"
            self._available = False
            self._probed_at = now
            return False

        try:
            listed = lister(plugin_id=self._body_id)
            if inspect.isawaitable(listed):
                listed = await self._await(listed)
        except Exception as exc:  # noqa: BLE001 - 探测失败是常态，不是错误
            self.last_error = "%s: %s" % (type(exc).__name__, exc)
            self._available = False
            self._probed_at = now
            return False

        names = set()
        for item in listed or ():
            if isinstance(item, dict):
                names.add(str(item.get("name") or ""))
            else:
                names.add(str(getattr(item, "name", "") or ""))
        known = names & KNOWN_APIS

        # list 不是权威来源：实测宿主日志写着「载=3（… maibot-body-emulator …）」，
        # 同一时刻 list 却只回三个别的插件。所以列不出来时不能判死，
        # 要把 id 的各种写法都真调一遍，以「拿到该接口的特征字段」为唯一判据。
        # 也不能只看「有没有返回」——宿主对不存在的 API 会回空壳 {ok: true}。
        notes: List[str] = []
        if not known:
            for pid in _ID_CANDIDATES:
                for candidate in ("body_sensation", "get_state"):
                    probe = await self._call(candidate, _override_id=pid)
                    if isinstance(probe, dict) and any(
                            k in probe for k in _SIGNATURE_KEYS[candidate]):
                        known = {candidate}
                        self._body_id = pid          # 记住哪个写法能路由
                        break
                    detail = ""
                    if isinstance(probe, dict):
                        detail = str(probe.get("error") or "")[:70]
                    notes.append("%s.%s:%s" % (pid, candidate, detail or "空返回"))
                if known:
                    break
        self._probe_notes = notes[:9]

        self._available = bool(known)
        # 读接口二选一：新版走 body_sensation（口径齐全），老版只能退回 get_state
        self._read_api = ("body_sensation" if "body_sensation" in known
                          else ("get_state" if "get_state" in known else ""))
        self._probed_at = now
        if self._available:
            # 探通了就别留着启动期那条旧错（「未找到提供方」），否则 link.json
            # 会一直看着像没连上。
            self.last_error = "在线（%s.%s）" % (self._body_id, self._read_api)
        elif not self.last_error or self.last_error.startswith("在线"):
            self.last_error = "身体插件没有可用接口：%s" % sorted(names)
        return self._available

    # ---------------------------------------------------------------- RPC

    async def _await(self, awaitable: Any) -> Any:
        """等一个 RPC 结果，带超时。超时单独抛，便于在 last_error 里留证据。"""
        if self._timeout <= 0:
            return await awaitable
        return await asyncio.wait_for(awaitable, timeout=self._timeout)

    async def _call(self, api: str, *, _override_id: str = "", **args: Any) -> Dict[str, Any]:
        """调一个公开 API，永不抛。失败返回 {"ok": False, "error": ...}。

        _override_id 只给探测用：宿主里同一个插件可能有多种 id 写法，
        得逐个试才知道哪个能路由。
        """
        if self._ctx is None:
            return {"ok": False, "error": "没有宿主上下文"}
        caller = getattr(getattr(self._ctx, "api", None), "call", None)
        if not callable(caller):
            return {"ok": False, "error": "宿主没有 api.call"}
        try:
            target_id = _override_id or self._body_id
            result = caller("%s.%s" % (target_id, api), version="1", **args)
            # 宿主实现有同步返回也有协程，两种都要接住；否则同步的测试替身
            # 会被判成「返回不是字典」，而那是我们自己的兼容 bug。
            if inspect.isawaitable(result):
                result = await self._await(result)
        except asyncio.TimeoutError:
            self.last_error = "%s 超时" % api
            return {"ok": False, "error": self.last_error, "timeout": True}
        except Exception as exc:  # noqa: BLE001 - RPC 层故障必须降级
            self.last_error = "%s: %s" % (type(exc).__name__, exc)
            return {"ok": False, "error": self.last_error}
        if not isinstance(result, dict):
            self.last_error = "%s 返回不是字典" % api
            return {"ok": False, "error": self.last_error}
        reason = _failed(result)
        if reason:
            self.last_error = "%s: %s" % (api, reason)
        return result

    # ---------------------------------------------------------------- 读

    async def sensation(self) -> Optional[Dict[str, Any]]:
        """body_sensation 的原样返回（含 words / raw / ill / period）。

        刻意不做任何改写：叙事层要的就是「身体自己怎么说」，一旦我们在这里
        开始挑字段，身体以后加维度我们又要跟着改一遍。失败返回 None ——
        老版本身体没有这个接口，那就当「没有体感」，不拿 get_state 凑一个
        形状不同的东西冒充它。
        """
        raw = await self._call("body_sensation")
        if _failed(raw):
            return None
        return raw

    async def wake_by_message(self, *, hold_minutes: Optional[float] = None) -> Dict[str, Any]:
        """请求身体被消息叫醒（联动模式下身体不会自己响应消息）。"""
        args: Dict[str, Any] = {}
        if hold_minutes is not None:
            args["hold_minutes"] = float(hold_minutes)
        return await self._call("wake_by_message", **args)

    async def read(self) -> Optional[Dict[str, float]]:
        """归一化到**我们的** needs 语义（0..1）。

        口径（照 麦麦身体-对外API.md，每条都是踩过的坑）：

          energy(0..100，高=充沛)  -> fatigue = 1 - energy/100
          satiety(0..100，高=饱)   -> hunger  = (100 - satiety)/100
          stress(0..100，高=紧绷)  -> stress
          mood(-60..+40，0=平常)   -> (mood + 60)/100
          raw.health(0..100)       -> health
          ill.sick                 -> sick（0/1），**不看 health**
          period.on_period         -> on_period（0/1）

        为什么 mood 不做对称映射：身体的 mood 上界只有 +40、下界 -60，这是
        「心境底色」的真实带宽；按 (tone+60)/100 线性铺满后，平常 0 落在 0.6，
        正好对上 Needs.mood 默认 0.55 那一片「略偏正」的常态。对称映射会把
        平常压到 0.5 以下，与我们本地影子模型的口径对不上。

        读不到的量一律不放进返回值（见模块头第 2 条）。
        """
        window = await self.sensation()
        legacy = False
        if window is None:
            window = await self._sensation_from_state()
            legacy = True
        if window is None:
            return None

        out: Dict[str, float] = {}
        raw = window.get("raw") if isinstance(window.get("raw"), dict) else {}

        energy = _num(window, "energy")
        if energy is None:
            energy = _num(raw, "energy")
        if energy is not None:
            out["fatigue"] = _clamp01(1.0 - energy / 100.0)

        satiety = _num(window, "satiety")
        if satiety is not None:
            out["hunger"] = _clamp01((100.0 - satiety) / 100.0)
        else:
            hunger = _num(raw, "hunger")
            if hunger is not None:
                out["hunger"] = _clamp01(hunger / 100.0)

        stress = _num(window, "stress")
        if stress is None:
            stress = _num(raw, "stress")
        if stress is not None:
            out["stress"] = _clamp01(stress / 100.0)

        health = _num(raw, "health")
        if health is None:
            health = _num(window, "health")
        if health is not None:
            out["health"] = _clamp01(health / 100.0)

        mood = self._mood_of(window, raw, legacy)
        if mood is not None:
            out["mood"] = mood

        # 睡眠债（v1.5 新增的 sleep 块）：身体给的是「小时」，交给 physiology
        # 的 _debt_unit 换算成 0..1 的满量程——这样两边口径一致，不会把它当成
        # 已经归一化的比例。
        sleep = window.get("sleep") if isinstance(window.get("sleep"), dict) else {}
        debt_h = _num(sleep, "debt_h")
        if debt_h is None:
            debt_h = _num(sleep, "sleep_debt")
        if debt_h is not None:
            out["sleep_debt_h"] = float(debt_h)

        # 生病只看 ill.sick：身体里 health 是「长期综合健康」，普通感冒、
        # 低烧期间它照样是 96~100，拿它判断必然漏报。
        ill = window.get("ill") if isinstance(window.get("ill"), dict) else {}
        sick = ill.get("sick")
        if isinstance(sick, bool):
            out["sick"] = 1.0 if sick else 0.0

        period = window.get("period") if isinstance(window.get("period"), dict) else {}
        on_period = period.get("on_period")
        if isinstance(on_period, bool):
            out["on_period"] = 1.0 if on_period else 0.0

        sleeping = window.get("sleeping")
        if isinstance(sleeping, bool):
            out["sleeping"] = 1.0 if sleeping else 0.0

        return out or None

    @staticmethod
    def _mood_of(window: Dict[str, Any], raw: Dict[str, Any], legacy: bool) -> Optional[float]:
        """心境归一化：取 mood(-60~40)，也就是身体的 mood_tone，不是 valence。

        legacy=True 表示身体没有 body_sensation（< 1.5.0）：那条路拿不到
        mood_tone，只能拿瞬时 valence 顶 —— 这是唯一的退让，写在这里而不是
        藏在分支里，免得以后有人以为我们一直用的都是 valence。
        """
        tone = _num(window, "mood")
        if tone is None:
            tone = _num(raw, "mood_tone")
        if tone is not None:
            return _clamp01((tone + 60.0) / 100.0)
        if not legacy:
            return None
        valence = _num(raw, "mood_valence")
        if valence is None:
            return None
        return _clamp01(0.5 + valence / 200.0)

    async def _sensation_from_state(self) -> Optional[Dict[str, Any]]:
        """老版本身体（< 1.5.0）的退路：把 get_state 拼成 body_sensation 的形状。

        拼法是「口径对齐」而不是「字段照搬」：get_state 只有 hunger/thirst，
        这里翻成正向的 satiety/hydration，后面归一化的代码就只留一份。
        ill 与 period 刻意留空 —— get_state 没有生病布尔量与生理期，
        宁可不给，也不拿 health 猜一个出来。
        """
        state = await self._call("get_state")
        if _failed(state):
            return None
        if _num(state, "energy") is None and _num(state, "hunger") is None:
            return None
        hunger = _num(state, "hunger")
        raw = {
            "hunger": hunger,
            "thirst": _num(state, "thirst"),
            "mood_tone": _num(state, "mood_tone"),
            "mood_valence": _num(state, "mood_valence"),
            "health": _num(state, "health"),
        }
        return {
            "energy": _num(state, "energy"),
            "satiety": None if hunger is None else 100.0 - hunger,
            "stress": _num(state, "stress"),
            "raw": {k: v for k, v in raw.items() if v is not None},
            "sleeping": state.get("sleeping"),
            "ill": {},
            "period": {},
            "legacy": True,
        }

    # ---------------------------------------------------------------- 写

    async def write(self, actions: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        """把行为记账写回身体。一条失败不影响其余条，全程不抛。

        actions 里每条的规范形态（其余键忽略）：

          {"op": "apply_emotion", "valence": 30, "stress_delta": 5,
           "label": "月考排名下滑", "request_id": "evt-..."}
          {"op": "log_exercise", "exercise": "去操场跑步", "minutes": 30}
          {"op": "log_meal", "items": [{"label": "番茄炒蛋", "amount_g": 180}],
           "note": "食堂", "meal_kind": "meal"}
          {"op": "log_drink", "items": "水", "portion": 1.0}

        兼容旧写法：种类可以写在 op / kind / type / action 里，值可以是四个
        规范名，也可以是 physiology.plan_writeback 那套别名（meal / mood /
        adjust_mood / drink）。
        """
        if actions is None:
            return []
        if isinstance(actions, dict):
            actions = [actions]
        results: List[Dict[str, Any]] = []
        for action in actions:
            if not isinstance(action, dict):
                results.append({"op": "", "ok": False, "accepted": None, "refused": "",
                                "request_id": "", "error": "动作不是字典", "data": {}})
                continue
            results.append(await self._one(action))
        return results

    async def _one(self, action: Dict[str, Any]) -> Dict[str, Any]:
        """分派一条动作。幂等、否决、失败三种结局都在这里定性。"""
        op = self._op_of(action)
        if not op:
            bad = action.get("op") or action.get("kind") or action.get("type") or ""
            return {"op": str(bad), "ok": False, "accepted": None, "refused": "",
                    "request_id": "", "error": "未知写入类型：%s" % (bad,), "data": {}}

        rid = self._request_id(op, action)
        cached = self._sent.get(rid)
        if cached is not None:
            # 同一 request_id 已经拿到过真实答复：不再打一次 RPC。
            # 身体那边虽有幂等表，但它重启就清空；我们这份多挡一层，
            # 也顺手省掉一次跨进程往返。
            replay = dict(cached)
            replay["cached"] = True
            return replay

        raw = await self._dispatch(op, action, rid)
        receipt = self._receipt(op, rid, raw)
        if receipt["ok"]:
            # 只记「答复过的」；传输失败不留，否则一次超时就把这条动作永久封死
            self._remember(rid, receipt)
        return receipt

    @staticmethod
    def _op_of(action: Dict[str, Any]) -> str:
        for key in ("op", "kind", "type", "action"):
            value = action.get(key)
            if not isinstance(value, str):
                continue
            name = _OP_ALIAS.get(value.strip().lower())
            if name:
                return name
        return ""

    def _request_id(self, op: str, action: Dict[str, Any]) -> str:
        """幂等键：优先用调用方给的，没有就按内容派生。

        派生（而不是随机）的理由：同一个动作被重放两次必须得到同一个键，
        否则「重试」会变成「生效两次」。代价是同一天两份内容完全一样的动作
        会共用一个键、第二份被吃掉 —— 所以真正一次性、不能丢的动作
        （吃了什么、跑了多久）请显式给 request_id，physiology 就是这么做的。
        """
        given = action.get("request_id") or action.get("id") or action.get("rid")
        if isinstance(given, str) and given.strip():
            return given.strip()[:96]
        parts = [self._source, op]
        for key in _ID_FIELDS.get(op, ()):
            value = action.get(key)
            if value in (None, "", [], {}):
                continue
            parts.append("%s=%s" % (key, _brief(value)))
        for key in ("at", "slot", "date"):
            value = action.get(key)
            if isinstance(value, str) and value:
                parts.append("%s=%s" % (key, value[:24]))
        return "|".join(parts)[:96]

    def _remember(self, rid: str, receipt: Dict[str, Any]) -> None:
        self._sent[rid] = dict(receipt)
        while len(self._sent) > SENT_LIMIT:
            self._sent.pop(next(iter(self._sent)), None)

    async def report_environment(self, indoor: Any, location: str = "",
                                 *, source: str = "maibot-mai-student",
                                 request_id: str = "") -> Dict[str, Any]:
        """告诉身体「她现在是室内还是室外、在哪」。

        身体那边只认真布尔与 1/0：字符串 "indoor" 会被拒（返回 ok:false），
        所以这里必须自己判成布尔，判不出来就不发——宁可不声明，也不瞎声明。
        """
        flag = _as_bool(indoor)
        if flag is None:
            return {"ok": False, "op": "report_environment",
                    "error": "无法判定室内外：%r" % (indoor,), "data": {}}
        args: Dict[str, Any] = {"indoor": bool(flag)}
        if location:
            args["location"] = str(location)[:60]
        args["source"] = source
        rid = request_id or ("env-%d" % int(self._clock() * 1000))
        args["request_id"] = rid
        raw = await self._call("report_environment", **args)
        return {"ok": bool(raw.get("ok")), "op": "report_environment",
                "accepted": raw.get("accepted"), "error": str(raw.get("error") or ""),
                "request_id": rid, "data": raw}

    async def _dispatch(self, op: str, action: Dict[str, Any], rid: str) -> Dict[str, Any]:
        """按种类拼参数。参数名必须与身体那边的形参一致，否则会被当成未知实参。"""
        if op == OP_EMOTION:
            args: Dict[str, Any] = {
                "valence": _num(action, "valence") or 0.0,
                "stress_delta": _num(action, "stress_delta") or 0.0,
                "depression_delta": _num(action, "depression_delta") or 0.0,
                "tone_delta": _num(action, "tone_delta") or 0.0,
                "label": _text_of(action.get("label"))[:80],
                "reason": _text_of(action.get("reason") or action.get("label"))[:160],
                "source": self._source,
                "request_id": rid,
            }
            intensity = _num(action, "intensity")
            if intensity is not None:
                args["intensity"] = intensity
            emotion = action.get("emotion")
            if isinstance(emotion, dict):
                # 预留通道：整包透传，认不出的维度会原样回在 ignored 里
                args["emotion"] = emotion
            return await self._call("apply_emotion", **args)

        if op == OP_EXERCISE:
            name = ""
            for key in ("exercise", "name", "label", "title", "text", "summary"):
                candidate = action.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    name = candidate.strip()
                    break
            minutes = _num(action, "minutes")
            if minutes is None:
                minutes = 30.0
            return await self._call(
                "log_exercise",
                kind=name[:60] or "运动",
                minutes=minutes,
                note=_text_of(action.get("note"))[:120],
                source=self._source,
                request_id=rid,
            )

        if op == OP_MEAL:
            kind = _text_of(action.get("meal_kind") or action.get("feed_kind")).strip().lower()
            if kind not in _MEAL_KINDS:
                # 「午餐」「午饭」这类中文餐段名身体会自己纠正成 meal，
                # 但别让它白纠正一次：这里先归到 meal。
                kind = "meal"
            portion = _num(action, "portion")
            return await self._call(
                "log_meal",
                items=_items_of(action.get("items")),
                kind=kind,
                portion=1.0 if portion is None else portion,
                note=_text_of(action.get("note") or action.get("text"))[:120],
                request_id=rid,
            )

        if op == OP_MEDICATION:
            # 吃药：items 是药名列表，stopped=True 表示停药（疗程吃完或退烧）。
            # 身体那边现在还没有这个接口——对方上线前这里只会拿到
            # 「未知 API」的失败回执，不影响其余写回，也不影响本地推进。
            return await self._call(
                "log_medication",
                items=_items_of(action.get("items")),
                stopped=action.get("stopped") is True,
                note=_text_of(action.get("note") or action.get("text"))[:120],
                source=self._source,
                request_id=rid,
            )

        if op == OP_REQUEST_MEDICATION:
            # 开药申请：severity 0..1，scene 是 school/home。身体接了之后
            # 想开药就回调学生侧的 set_medication；不开直接拒，学生侧
            # 第二天病没好会再申请。
            severity = _num(action, "severity")
            return await self._call(
                "request_medication",
                severity=0.0 if severity is None else severity,
                scene=_text_of(action.get("scene")).strip()[:16],
                note=_text_of(action.get("note") or action.get("text"))[:120],
                source=self._source,
                request_id=rid,
            )

        portion = _num(action, "portion")
        kind = _text_of(action.get("drink_kind")).strip().lower() or "drink"
        return await self._call(
            "log_drink",
            items=_text_of(_items_of(action.get("items"))),
            kind=kind,
            portion=1.0 if portion is None else portion,
            note=_text_of(action.get("note") or action.get("text"))[:120],
            request_id=rid,
        )

    def _receipt(self, op: str, rid: str, raw: Dict[str, Any]) -> Dict[str, Any]:
        """把身体的回执压成我们的一等公民：ok / accepted / refused。

        坑：log_meal 与 log_drink 的 accepted 是**被受理的条目列表**，不是投票；
        log_exercise 的 accepted 才是布尔否决。所以这里只把 True/False 当投票，
        列表一律理解成「受理了，明细见 data」—— 否则每一顿成功的饭都会被当成
        「身体否决了这一餐」。
        """
        error = _failed(raw)
        accepted_raw = raw.get("accepted") if isinstance(raw, dict) else None
        if isinstance(accepted_raw, bool):
            accepted: Optional[bool] = accepted_raw
        elif accepted_raw is None:
            accepted = None
        else:
            accepted = True
        refused = str(raw.get("refused") or "") if isinstance(raw, dict) else ""
        if accepted is False and not refused:
            refused = "身体否决了这次操作"
        return {
            "op": op,
            "ok": not error,
            "accepted": accepted,
            "refused": refused,
            "duplicate": bool(raw.get("duplicate")) if isinstance(raw, dict) else False,
            "request_id": str(raw.get("request_id") or rid) if isinstance(raw, dict) else rid,
            "error": error,
            "data": _digest(op, raw) if isinstance(raw, dict) else {},
        }


class NullBridge:
    """没有身体时的空实现：available 恒假，read / sensation 恒 None。

    physiology 拿它当「不在线」，全程走本地影子模型。write 返回空列表而不是
    失败回执 —— 一个动作都没发出去，就不该凭空造回执。
    """

    available = False

    def __init__(self, reason: str = "身体插件不在线") -> None:
        self.last_error = reason or "身体插件不在线"

    @property
    def body_id(self) -> str:
        return BODY_ID

    async def probe(self, *, force: bool = False) -> bool:
        return False

    async def sensation(self) -> Optional[Dict[str, Any]]:
        return None

    async def read(self) -> Optional[Dict[str, float]]:
        return None

    async def write(self, actions: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        return []


async def open_bridge(ctx: Any = None, *, body_id: str = BODY_ID, source: str = SOURCE,
                      timeout: float = RPC_TIMEOUT, probe_ttl: float = PROBE_TTL,
                      force: bool = False) -> Any:
    """探测 + 建桥一步到位：探不到就返回 NullBridge。

    接线只需要一句 bridge = await open_bridge(self.ctx)：之后读、写、判
    available 三种用法在真桥和空桥上完全一致，调用方不用写 if。
    """
    if ctx is None:
        return NullBridge("没有宿主上下文")
    bridge = BodyBridge(ctx, body_id=body_id, source=source,
                        timeout=timeout, probe_ttl=probe_ttl)
    if await bridge.probe(force=force):
        return bridge
    return NullBridge(bridge.last_error or "身体插件不在线")


__all__ = [
    "BODY_ID", "SOURCE", "RPC_TIMEOUT", "PROBE_TTL", "SENT_LIMIT", "KNOWN_APIS",
    "OP_EMOTION", "OP_EXERCISE", "OP_MEAL", "OP_DRINK", "OPS",
    "BodyBridge", "NullBridge", "open_bridge",
]
