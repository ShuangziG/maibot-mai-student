# -*- coding: utf-8 -*-
"""表达层 · LLM 润色（只允许改措辞，不允许改事实）。

分工写死在这里：
- 模板（voice.templates.render）是**事实的载体**，它先跑完，永远能出话；
- LLM 只是**换个说法**。它加一个科目、报一个分数、编一个人名，这条就被丢掉，
  原样返回模板文本；
- 它若超时、报错、返回空、返回多段、返回长度不对，同样丢掉，**绝不抛给上层**。

因此 engine 可以无条件 await polish()：最差的结果就是「跟没接 LLM 一样」。

另外两件事也在这儿：
- 调用预算（纯内存，按天重置）：避免每个 slot 都去敲一次模型；
- prompt 构造器：输入是结构化的（事件字段 + 模板句 + 禁止事项），
  「不许改变事实」写在 prompt 正文里，不靠模型自觉。
"""
from __future__ import annotations

import asyncio
import copy as _copy
import inspect
import re
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Callable, List, Mapping, Optional, Sequence

try:  # 插件里按宿主的方式导入
    from core.models import SUBJECTS_ALL, LifeEvent
    from voice.templates import History, render, resolve_stage
except ImportError:  # 作为包被间接导入时退回相对导入
    from ..core.models import SUBJECTS_ALL, LifeEvent  # type: ignore[no-redef]
    from .templates import History, render, resolve_stage  # type: ignore[no-redef]

__all__ = [
    "polish", "build_prompt", "CallBudget", "DEFAULT_BUDGET", "reset_budget",
    "describe_gap", "PROMPT_BAN",
]

_FENCE = chr(96) * 3          # 代码围栏，用 chr 拼出来，避免源码里出现三连反引号


# ================================================================ 一、预算
@dataclass
class CallBudget:
    """每日 LLM 调用预算（纯内存，不落盘）。

    limit 可注入：测试用 CallBudget(limit=2) 就能验证「用完不再调」。
    跨天自动清零 —— 用日期串比对，不依赖定时器。
    """

    limit: int = 40
    used: int = 0
    day: str = ""

    @property
    def remaining(self) -> int:
        return max(0, int(self.limit) - int(self.used))

    def roll(self, today: str) -> None:
        if today != self.day:
            self.day = today
            self.used = 0

    def try_spend(self, today: str) -> bool:
        """够用就扣一次并返回 True；不够返回 False（调用方直接走模板）。"""
        self.roll(today)
        if self.used >= max(0, int(self.limit)):
            return False
        self.used += 1
        return True

    def reset(self) -> None:
        self.used = 0
        self.day = ""


DEFAULT_BUDGET = CallBudget()


def reset_budget() -> None:
    """清空进程级预算（重开一局 / 测试用）。"""
    DEFAULT_BUDGET.reset()


def _today() -> str:
    return date.today().isoformat()


# ================================================================ 二、事实守卫
_NUM_RE = re.compile(r"[0-9]+(?:[.][0-9]+)?")
_TIME_RE = re.compile(r"[0-9]{1,2}[:：][0-9]{2}")
_FENCE_RE = re.compile(re.escape(_FENCE) + r".*?" + re.escape(_FENCE), re.S)

# LLM 常见的「不干活」信号：命中任何一条就当这次没成功。
PROMPT_BAN = (
    "抱歉", "对不起", "无法", "作为AI", "作为一个", "语言模型", "我不能",
    _FENCE, "json", "JSON", "prompt", "system", "改写：", "输出：", "答案：",
)

_LEAD_LABELS = ("改写：", "改写:", "句子：", "句子:", "输出：", "输出:", "答案：",
                "答案:", "结果：", "结果:", "润色后：", "润色后:")
_WRAP_PAIRS = (("“", "”"), ('"', '"'), ("「", "」"), ("『", "』"), ("'", "'"))


def _numbers(text: str) -> set:
    return set(_NUM_RE.findall(text or ""))


def _times(text: str) -> set:
    return set(_TIME_RE.findall(text or ""))


def _subjects_in(text: str) -> set:
    blob = text or ""
    return {s for s in SUBJECTS_ALL if s in blob}


def _allowed_numbers(ev: Any, template: str) -> set:
    """模板里已有的数字 + 事件事实里的数字。别的数字都算「新增事实」。"""
    out = _numbers(template)
    meta = getattr(ev, "meta", None)
    if isinstance(meta, Mapping):
        for key in ("rank", "score", "total", "delta", "class_rank", "rank_delta"):
            value = meta.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                out |= _numbers(str(value))
    at = getattr(ev, "at", "")
    if isinstance(at, str):
        out |= _numbers(at)
    return out


def _allowed_names(ev: Any, state: Any) -> set:
    names = set()
    actors = getattr(ev, "actors", None)
    if isinstance(actors, (list, tuple)):
        names |= {a.strip() for a in actors if isinstance(a, str) and a.strip()}
    npcs = state.get("npcs") if isinstance(state, Mapping) else getattr(state, "npcs", None)
    if isinstance(npcs, (list, tuple)):
        for n in npcs:
            name = n.get("name") if isinstance(n, Mapping) else getattr(n, "name", None)
            if isinstance(name, str) and name.strip():
                names.add(name.strip())
    return names


def _clean(raw: Any) -> str:
    """清掉模型爱加的引号、前缀、代码块。返回空串表示这次不可用。"""
    if not isinstance(raw, str):
        return ""
    text = raw.replace("\ufeff", "").strip()
    if not text:
        return ""
    text = _FENCE_RE.sub(" ", text).strip()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) != 1:          # 一句就是一句，多段说明它在解释而不是在说话
        return ""
    text = lines[0]
    for label in _LEAD_LABELS:
        if text.startswith(label):
            text = text[len(label):].strip()
    for left, right in _WRAP_PAIRS:
        if len(text) >= 4 and text.startswith(left) and text.endswith(right):
            text = text[len(left):-len(right)].strip()
            break
    return text


def _accept(text: str, ev: Any, template: str, names: set,
            min_ratio: float, max_ratio: float) -> bool:
    """这条改写能不能用。宁可退回模板，也不放一条改坏事实的话出去。"""
    if not text:
        return False
    if any(mark in text for mark in PROMPT_BAN):
        return False
    if "{" in text or "}" in text:          # 模板占位漏出来了
        return False
    if "\n" in text:
        return False

    tpl_len = max(1, len(template))
    ratio = len(text) / tpl_len
    if ratio < min_ratio or ratio > max_ratio:
        return False

    # 科目：不许冒出模板与事件之外的科目
    ok_subjects = _subjects_in(template) | {s for s in [getattr(ev, "subject", None)] if s}
    if _subjects_in(text) - ok_subjects:
        return False

    # 数字 / 时刻：不许新增，也不许把模板里的数字吃掉
    allowed = _allowed_numbers(ev, template)
    if _numbers(text) - allowed:
        return False
    if _numbers(template) - _numbers(text):
        return False
    if _times(text) - (_times(template) | allowed):
        return False

    # 人名：名单里的人出现在改写里，就必须是模板里本来就有的
    tpl_names = {n for n in names if n in template}
    for name in names:
        if name in text and name not in tpl_names:
            return False

    # 在家的事件不许被改出学校场景：模型不听话时，这句直接退模板
    if (_meta_get(ev, "home", False) or _meta_get(ev, "free_time", False)):
        if any(w in text for w in _SCHOOL_WORDS):
            return False
    return True


# ================================================================ 三、prompt
_STYLE_LINES = (
    "第一人称，像本人随口记下这件小事，不是替她写作文。",
    "口语、短句，一句或两句；允许省主语，先写手上正在做的或眼前看见的，别写成书面语。",
    "具体到动作、物件、数字、地点，只挑一两个细节；不要空泛抒情，不要升华或用一句话总结人生。",
    "不用网络烂梗（破防、绝绝子、yyds 之类），不用 emoji，不用感叹号。",
    "不排比、不对偶，不用「不是……而是……」来凑节奏，不连续用破折号；别每句都解释感受或意义，不喊正能量口号。",
)

# 只改口吻，不改事实和长度；初中别装成熟，大学别写成招生宣传。
_STAGE_STYLE = {
    "junior": "中国初中生，讲话直白，带点孩子气的认真或嘟囔，不用写成小作文。",
    "senior": "中国高中生，像课间跟熟人随口讲一句，语气收着点，不端着。",
    "college": "中国大学生，有一说一，可以自嘲、嫌麻烦或说句风凉话，不装学霸，不硬煽情。",
}


def build_prompt(ev: Any, template_text: str, state: Any = None, *,
                 target_len: Optional[int] = None) -> str:
    """构造给 LLM 的输入。结构固定：事实 -> 必须保留 -> 风格 -> 禁止 -> 输出格式。

    事实部分是逐行罗列的，模型改不动结构；禁止事项写死，不靠模型自觉。
    """
    template_text = template_text if isinstance(template_text, str) else ""
    if target_len is None:
        target_len = max(12, len(template_text))
    lo = max(8, int(target_len * 0.8))
    hi = max(lo + 4, int(target_len * 1.3))

    subject = getattr(ev, "subject", None) or "无"
    actors = getattr(ev, "actors", None)
    actor_list = ([a for a in actors if isinstance(a, str) and a]
                  if isinstance(actors, (list, tuple)) else [])
    kind = getattr(ev, "kind", "") or "生活"
    slot = getattr(ev, "slot", "") or "未知"
    at = getattr(ev, "at", "") or "未知"
    try:
        valence = float(getattr(ev, "valence", 0.0))
    except (TypeError, ValueError):
        valence = 0.0
    valence_text = "偏负面" if valence < -0.15 else ("偏正面" if valence > 0.15 else "中性")

    must_keep = []
    for s in _subjects_in(template_text):
        must_keep.append("科目名「" + s + "」")
    for n in actor_list:
        if n in template_text:
            must_keep.append("人名「" + n + "」")
    for num in sorted(_numbers(template_text)):
        must_keep.append("数字「" + num + "」")
    for t in sorted(_times(template_text)):
        must_keep.append("时刻「" + t + "」")
    must_keep_text = "、".join(must_keep) if must_keep else "（这句里没有必须原样保留的专名或数字）"

    tags = []
    self_state = state.get("self") if isinstance(state, Mapping) else getattr(state, "self_state", None)
    tag_src = (self_state.get("tags") if isinstance(self_state, Mapping)
               else getattr(self_state, "tags", None))
    if isinstance(tag_src, (list, tuple)):
        tags = [t for t in tag_src if isinstance(t, str) and t][:6]

    lines = [
        "# 任务",
        "下面这条已经发生过的事，已经有一句现成的话。把这句话换个说法，说得更像这个人自己说的。",
        "你只做「换措辞」这一件事，不重新编故事。",
        "",
        "# 事实（一个字都不许改）",
        "事件类型：" + str(kind),
        "发生时段：" + str(slot),
        "发生时间：" + str(at),
        "涉及科目：" + str(subject),
        "在场人物：" + ("、".join(actor_list) if actor_list else "无"),
        "情绪倾向：" + valence_text,
    ]
    # 在家（放学后 / 周末）：得先告诉模型人在哪，否则它会自己补一个「课间」
    home = bool(_meta_get(ev, "home", False)) or bool(_meta_get(ev, "free_time", False))
    if home:
        lines.append("发生地点：家里（她不在学校）")
    if tags:
        lines.append("人物标签：" + "、".join(tags))
    lines += [
        "现成的句子：" + template_text,
        "",
        "# 必须原样保留",
        must_keep_text,
        "句子的意思、事件结果、时间先后都不能变；不要补写「后来怎么样了」。",
        "",
        "# 风格",
    ]
    lines.append("- " + _STAGE_STYLE[resolve_stage(state, ev)])
    lines += ["- " + s for s in _STYLE_LINES]
    lines += [
        "- 字数控制在 " + str(lo) + " 到 " + str(hi) + " 字之间。",
        "",
        "# 禁止",
        "- 不许新增事实：不许加人名、科目、分数、名次、时间、地点、天气、身体状况。",
        "- 不许删掉事实：现成句子里的数字、科目、人名必须还在。",
        "- 不许改数字，不许把「第三节课」写成别的时段。",
    ]
    if home:
        lines.append("- 她在家：不许写课间、教室、讲台、晚自习、上课铃、办公室、小卖部、"
                     "传达室这类学校里的东西，也不许写她「上学」「放学」。")
    lines += [
        "- 不许解释、不许总结、不许分点、不许补充背景。",
        "- 不许输出引号、前缀（如「改写：」）、JSON、代码块或任何标记。",
        "",
        "# 输出",
        "只输出改写后的那一句话，不要换行，不要加任何说明。",
    ]
    return "\n".join(lines)


# ================================================================ 四、润色主流程
def _copy_event(ev: Any) -> Any:
    """复制一份再改，不动调用方的对象（引擎可能还要拿原文去落库）。

    actors / tags / meta / text 都可能是 None —— 脏数据也要能复制，
    否则后面整条事件会被原样带出去（带一个空 text）。
    """
    if isinstance(ev, LifeEvent):
        actors = list(ev.actors) if isinstance(ev.actors, (list, tuple)) else []
        tags = list(ev.tags) if isinstance(ev.tags, (list, tuple)) else []
        meta = dict(ev.meta) if isinstance(ev.meta, Mapping) else {}
        text = ev.text if isinstance(ev.text, str) else ""
        return replace(ev, actors=actors, tags=tags, meta=meta, text=text)
    try:
        return _copy.copy(ev)
    except Exception:  # noqa: BLE001
        return LifeEvent(at=str(getattr(ev, "at", "") or ""), slot=str(getattr(ev, "slot", "") or ""),
                         kind=str(getattr(ev, "kind", "生活") or "生活"), text="")


def _meta_get(ev: Any, key: str, default: Any = None) -> Any:
    meta = getattr(ev, "meta", None)
    if isinstance(meta, Mapping):
        return meta.get(key, default)
    return default


#: 在家的事件一旦被改出这些词，就说明模型把场景挪回学校了，整句退回模板。
_SCHOOL_WORDS = ("课间", "教室", "讲台", "晚自习", "上课铃", "办公室", "小卖部",
                 "传达室", "班主任", "值日", "早读")


def _state_enabled(state: Any) -> bool:
    if state is None:
        return True
    if isinstance(state, Mapping):
        meta = state.get("meta") or {}
        return bool(meta.get("enabled", True)) if isinstance(meta, Mapping) else True
    meta = getattr(state, "meta", None)
    return bool(getattr(meta, "enabled", True))


def _eligible(ev: Any, template: str, state: Any, enabled: bool, generate: Any) -> bool:
    if not enabled:
        return False
    if not callable(generate):
        return False
    if not _state_enabled(state):
        return False
    if _meta_get(ev, "no_llm", False):
        return False
    if len(template.strip()) < 6:      # 太短，没有润色余地
        return False
    return True


def _safe_event(ev: Any, state: Any, history: Any = None) -> Any:
    """最终兜底：一定给出一条 text 是人话的事件副本。"""
    try:
        copy_ev = _copy_event(ev)
    except Exception:  # noqa: BLE001
        copy_ev = LifeEvent(at="", slot="", kind="生活", text="")
    if not isinstance(getattr(copy_ev, "text", None), str) or not copy_ev.text.strip():
        try:
            copy_ev.text = render(copy_ev, state, history=history)
        except Exception:  # noqa: BLE001
            copy_ev.text = "就那么过去了。"
    return copy_ev


async def _call_generate(generate: Callable[[str], Any], prompt: str, timeout: float) -> str:
    """调模型。同步函数也接受；超时/异常交给上层统一回退。"""
    result = generate(prompt)
    if inspect.isawaitable(result):
        return await asyncio.wait_for(result, max(0.01, float(timeout)))
    return result  # 同步实现：直接当结果用


async def polish(events: Sequence[Any], state: Any, generate: Any, *,
                 budget: Optional[CallBudget] = None,
                 enabled: bool = True,
                 limit: Optional[int] = None,
                 timeout: float = 8.0,
                 min_ratio: float = 0.55,
                 max_ratio: float = 1.9,
                 max_events: int = 6,
                 history: Optional[History] = None) -> List[Any]:
    """把一批事件润色成人话。**永不抛异常**，最差等于没接 LLM。

    参数
    ----
    events   : 引擎产出的事件（LifeEvent 或任何带同名字段的对象）。
    state    : WorldState / dict；用来判断开关、取事实与人物名单。
    generate : 宿主注入的异步函数，签名 await generate(prompt: str) -> str。
    budget   : 每日调用预算；不给就用进程级 DEFAULT_BUDGET。
    enabled  : 配置里的 LLM 开关（False = 全走模板）。
    limit    : 覆盖预算上限（测试 / 配置热改）。
    timeout  : 单次调用超时秒数，超了就回退模板。
    min_ratio / max_ratio : 改写后长度相对模板的允许区间，出界当失败。
    max_events: 一批里最多润色几条，防止一次补算把模型刷穿。
    history  : 模板近用记录（与 render 共用）。

    返回与输入等长的新列表，每条 text 都是人话（改写成功）或模板原文。
    """
    out: List[Any] = []
    try:
        items = list(events or [])
    except Exception:  # noqa: BLE001
        return out

    bud = budget if isinstance(budget, CallBudget) else DEFAULT_BUDGET
    if limit is not None:
        try:
            bud.limit = max(0, int(limit))
        except (TypeError, ValueError):
            pass
    today = _today()
    calls = 0
    names: Optional[set] = None

    for ev in items:
        copy_ev = None
        template = ""
        try:
            copy_ev = _copy_event(ev)
            raw_text = getattr(copy_ev, "text", "")
            template = raw_text.strip() if isinstance(raw_text, str) else ""
            if not template:
                template = render(copy_ev, state, history=history)
            copy_ev.text = template
            if names is None:
                names = _allowed_names(copy_ev, state)

            if (calls >= max(0, int(max_events))
                    or not _eligible(copy_ev, template, state, enabled, generate)):
                out.append(copy_ev)
                continue
            if not bud.try_spend(today):
                out.append(copy_ev)   # 预算耗尽，剩下的全走模板
                continue

            calls += 1
            prompt = build_prompt(copy_ev, template, state)
            try:
                raw = await _call_generate(generate, prompt, timeout)
            except Exception:  # noqa: BLE001 - 超时/报错/取消都退回模板
                out.append(copy_ev)
                continue

            cleaned = _clean(raw)
            if _accept(cleaned, copy_ev, template, names, min_ratio, max_ratio):
                copy_ev.text = cleaned
            out.append(copy_ev)
        except Exception:  # noqa: BLE001 - 任何意外都退回「原样」
            out.append(_safe_event(ev if copy_ev is None else copy_ev, state, history))

    while len(out) < len(items):   # 数量对齐：上层按 events 顺序落库
        out.append(_safe_event(items[len(out)], state, history))
    return out


# ================================================================ 五、旁白
def describe_gap(days: float, slots: int = 0) -> str:
    """离线很久之后打开时的一句过渡话（不逐格补算时用）。

    纯模板，不调 LLM —— 这句话不能等模型。
    """
    try:
        d = float(days)
    except (TypeError, ValueError):
        d = 0.0
    if d >= 7:
        return "这段时间就这么过去了，具体哪天干了什么，已经记不清了。"
    if d >= 2:
        return "好像有好几天没顾上想这些，事情堆在一起了。"
    if d >= 1:
        return "一天就这么过去了。"
    if slots > 0:
        return "过了一阵子，才想起来看时间。"
    return "过了会儿。"
