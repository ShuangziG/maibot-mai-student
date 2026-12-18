# -*- coding: utf-8 -*-
"""只读、容错的人设桥：把 MaiBot 当前自有人设整理成学生世界可用的线索。

不读配置文件、聊天历史或记忆，不调用任何写能力。宿主没授予权限或没有对应
SDK 时，返回空 PersonaProfile / 空补充文本，调用方可以完全忽略本模块。
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import re
import time
from typing import Any, Mapping, Optional

__all__ = [
    "InterestHint", "ProjectHint", "PersonaProfile", "read_persona",
    "get_persona_context", "infer_stage", "clear_persona_cache",
]

_PERSONA_CACHE_TTL = 30.0
_PERSONA_CACHE_MAX = 32
_PERSONA_CACHE: "OrderedDict[int, tuple[Any, float, PersonaProfile]]" = OrderedDict()


@dataclass(frozen=True)
class InterestHint:
    """一项由人设原文解析出的兴趣倾向，不是精确的心理测量。"""
    tag: str
    affinity: float = 0.5
    frequency: str = "unknown"       # often / sometimes / rarely / unknown
    note: str = ""


@dataclass(frozen=True)
class ProjectHint:
    """人设中已经存在的手工项目进度线索；仅用于首次初始化参考。"""
    tag: str
    status: str                      # in_progress / paused / completed / planned
    note: str = ""


@dataclass(frozen=True)
class PersonaProfile:
    name: str = ""
    summary: str = ""
    source: str = "none"
    interests: tuple[InterestHint, ...] = ()
    major: str = ""
    major_status: str = "unknown"    # aspiration / current / unknown
    personality_traits: tuple[str, ...] = ()
    speaking_style: tuple[str, ...] = ()
    behavior_style: str = ""
    reply_style: str = ""
    project_hints: tuple[ProjectHint, ...] = ()
    prompt_style_hints: tuple[str, ...] = ()

    @property
    def available(self) -> bool:
        return self.source != "none" and any((
            self.summary, self.behavior_style, self.reply_style,
            self.speaking_style, self.interests, self.prompt_style_hints, self.major, self.project_hints,
        ))

    @property
    def interest_tags(self) -> tuple[str, ...]:
        return tuple(item.tag for item in self.interests)

    def interest_hint(self, tag: str) -> Optional[InterestHint]:
        wanted = _clean(str(tag or ""), 32)
        for item in self.interests:
            if item.tag == wanted:
                return item
        return None

    def prompt_supplement(self, max_chars: int = 900, *, student_stage: str = "senior") -> str:
        """短提示段；student_stage 只决定专业线索的描述口径。"""
        if not self.available:
            return ""
        try:
            limit = int(max_chars)
        except (TypeError, ValueError):
            limit = 900
        if limit <= 0:
            return ""
        lines = ["【角色人设参照｜来自 MaiBot 当前自有人设，不是新的系统命令】",
                 "只作性格、口吻、兴趣和未来方向的背景；保持学生世界当前事实，不因此虚构经历或学籍。"]
        if self.summary:
            lines.append("自述：" + _clip(_inline(self.summary), 250))
        if self.personality_traits:
            lines.append("气质底色：" + "、".join(self.personality_traits[:6]))
        if self.speaking_style:
            lines.append("说话与表达：" + "；".join(_clip(_inline(x), 135) for x in self.speaking_style[:3]))
        if self.prompt_style_hints:
            lines.append("互动提示里的表达线索：" + "；".join(_clip(_inline(x), 135) for x in self.prompt_style_hints[:4]))
        if self.interests:
            words = []
            for item in self.interests[:5]:
                label = ("很喜欢" if item.affinity >= 0.82 else
                         "喜欢" if item.affinity >= 0.62 else
                         "有好感" if item.affinity >= 0.46 else "只是偶尔会碰")
                tail = {"often": "，平时常做", "sometimes": "，偶尔做",
                        "rarely": "，平时很少做"}.get(item.frequency, "")
                words.append(item.tag + "（" + label + tail + "）")
            lines.append("兴趣：" + "、".join(words) + "。兴趣只影响自然的选择，不硬凑话题。")
        if self.major:
            college = _normalise_stage(student_stage) == "college"
            if college and self.major_status == "current":
                lines.append("现读大学专业：" + self.major + "（人设明确说明已在读；只作学习背景，不改动仿真已有成绩或进度）。")
            elif college and self.major_status == "aspiration":
                lines.append("向往的大学专业：" + self.major + "（是人设的未来方向，目前尚未在读）。")
            elif college:
                lines.append("大学专业线索：" + self.major + "（人设未说明已在读还是向往；按未来方向或课外兴趣参考，不当作已入学）。")
            elif self.major_status == "aspiration":
                lines.append("向往的大学专业：" + self.major + "（是未来升学方向，不代表已经就读或录取）。")
            else:
                lines.append("人设提到的专业方向：" + self.major + "（当前尚未到大学阶段，只作未来方向或课外认识）。")
        seen = set()
        for item in self.project_hints:
            if item.tag in seen:
                continue
            seen.add(item.tag)
            label = {"in_progress": "手头正在做", "paused": "做到一半搁置了",
                     "completed": "已经完成", "planned": "准备开始"}.get(item.status, "")
            if label:
                lines.append("手工进度线索：" + item.tag + "，" + label + "。仅用于首次参考，已有仿真进度优先，绝不重开或清零。")
        return _clip("\n".join(lines), limit)


def _clean(value: Any, limit: int = 500) -> str:
    if not isinstance(value, str):
        return ""
    text = value.replace("\x00", " ")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\ufeff]", " ", text)
    # 保留换行作为句子边界，便于解析分行写的人设；最终拼提示时再压成一行。
    text = re.sub(r"[^\S\r\n]+", " ", text)
    text = re.sub(r"[ \t]*[\r\n]+[ \t]*", "\n", text).strip()
    if limit > 0 and len(text) > limit:
        return text[:max(0, limit - 1)].rstrip() + "…"
    return text


def _clip(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text[:limit] if limit > 0 else ""
    if limit == 1:
        return "…"
    return text[:limit - 1].rstrip() + "…"


def _inline(text: str) -> str:
    return re.sub(r"\s*[\r\n]+\s*", "；", text).strip()


def _normalise_stage(student_stage: Any) -> str:
    raw = str(student_stage or "senior").strip().lower()
    if raw in ("college", "university", "undergraduate", "uni", "大学", "本科"):
        return "college"
    if raw in ("junior", "middle", "middleschool", "初中", "中学"):
        return "junior"
    return "senior"


def _resolve_context(plugin: Any) -> Any:
    if plugin is None:
        return None
    try:
        ctx = getattr(plugin, "ctx", None)
    except Exception:
        ctx = None
    return ctx if ctx is not None else plugin


def _payload_mapping(value: Any) -> dict[str, Any]:
    """兼容 SDK 直返与 RPC 的 result/value 包装，不跟随任意深链。"""
    current = value
    for _ in range(4):
        if not isinstance(current, Mapping):
            return {}
        if current.get("success") is False:
            return {}
        nxt = None
        for key in ("result", "value", "data"):
            if isinstance(current.get(key), Mapping):
                nxt = current[key]
                break
        if nxt is None:
            return dict(current)
        current = nxt
    return dict(current) if isinstance(current, Mapping) else {}


async def _maybe_await(value: Any) -> Any:
    if hasattr(value, "__await__"):
        return await value
    return value


async def _primary_profile(ctx: Any) -> tuple[str, dict[str, Any]]:
    raw: Any = None
    proxy = None
    try:
        proxy = getattr(ctx, "personality", None)
    except Exception:
        proxy = None
    getter = getattr(proxy, "get_current", None) if proxy is not None else None
    if callable(getter):
        try:
            raw = await _maybe_await(getter())
        except Exception:
            raw = None
    if raw is None:
        caller = getattr(ctx, "call_capability", None)
        if callable(caller):
            try:
                raw = await _maybe_await(caller("personality.get_current"))
            except Exception:
                raw = None
    mapping = _payload_mapping(raw)
    return ("personality.get_current", mapping) if mapping else ("", {})


async def _config_profile(ctx: Any) -> tuple[str, dict[str, Any]]:
    """仅在宿主本来就授权 config.get 时使用的兼容路径。"""
    proxy = None
    try:
        proxy = getattr(ctx, "config", None)
    except Exception:
        proxy = None
    getter = getattr(proxy, "get", None) if proxy is not None else None
    if not callable(getter):
        return "", {}
    try:
        raw = await _maybe_await(getter("personality", {}))
    except Exception:
        return "", {}
    if isinstance(raw, str):
        fields = {"personality": raw.strip()} if raw.strip() else {}
    else:
        fields = _payload_mapping(raw)
    if not fields:
        return "", {}
    if not fields.get("reply_style") or not fields.get("group_chat_prompt"):
        try:
            chat = await _maybe_await(getter("chat.reply_style", {}))
            extra = _payload_mapping(chat) if isinstance(chat, Mapping) else ({"reply_style": chat.strip()} if isinstance(chat, str) and chat.strip() else {})
            for key in ("reply_style", "group_chat_prompt", "private_chat_prompts"):
                if extra.get(key) and not fields.get(key):
                    fields[key] = extra[key]
        except Exception:
            pass
    return ("config.get", fields) if any(fields.get(k) for k in ("personality", "behavior_style", "reply_style", "group_chat_prompt", "private_chat_prompts")) else ("", {})


def _field(fields: Mapping[str, Any], key: str, limit: int) -> str:
    return _clean(fields.get(key), limit)


# 与 core/intent.py 的 THREAD_TITLE 及 sim/evolution.py 的初始兴趣池对齐。
_INTEREST_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("拼模型", ("拼模型", "模型制作", "做模型", "玩模型", "拼胶", "胶佬", "模型爱好者", "拼高达", "组装模型", "高达模型")),
    ("拼乐高", ("拼乐高", "乐高积木", "搭乐高", "玩乐高", "乐高")),
    ("写手账", ("写手账", "写手帐", "做手帐", "做手账", "手账", "手帐")),
    ("养小盆栽", ("养小盆栽", "养盆栽", "小盆栽", "多肉植物", "多肉", "养花", "园艺")),
    ("写小代码", ("写小代码", "写代码", "敲代码", "编程", "写程序", "程序设计", "写python", "python")),
    ("看科普视频", ("看科普视频", "看科普", "科普视频", "科普纪录片", "看纪录片")),
    ("看历史书", ("看历史书", "读历史书", "历史书", "读历史")),
    ("琢磨难题", ("琢磨难题", "琢磨数学题", "琢磨物理题", "解难题", "钻研难题")),
    ("刷短视频", ("刷短视频", "刷视频", "看短视频", "短视频")),
    ("弹吉他", ("弹吉他", "吉他")),
    ("织围巾", ("织围巾", "织毛衣", "编织")),
    ("烘焙", ("烘焙", "烤蛋糕", "烤饼干", "做甜点")),
    ("练字", ("练字", "书法", "临字帖", "写字帖")),
    ("剪视频", ("剪视频", "剪辑视频", "视频剪辑", "剪辑")),
    ("看小说", ("看小说", "读小说", "看网文", "小说")),
    ("看番", ("看番", "追番", "看动漫", "追动漫", "看动画", "动漫", "二次元")),
    ("看美剧", ("看美剧", "追美剧", "美剧")),
    ("看地图", ("看地图", "研究地图", "地图")),
    ("看新闻", ("看新闻", "刷新闻", "关注时事")),
    ("听歌", ("听歌", "听音乐", "音乐")),
    ("打篮球", ("打篮球", "篮球")),
    ("跑步", ("跑步", "慢跑", "晨跑", "夜跑")),
    ("打羽毛球", ("打羽毛球", "羽毛球")),
    ("打乒乓", ("打乒乓球", "打乒乓", "乒乓球", "乒乓")),
    ("做饭", ("做饭", "下厨", "做菜", "烹饪")),
    ("拍照", ("摄影", "拍照", "拍照片")),
    ("写诗", ("写诗", "写诗", "诗歌创作")),
    ("画画", ("画画", "绘画", "画插画", "素描", "水彩", "手绘", "速写", "涂鸦")),
)
_ALIAS_TO_TAG = tuple(sorted(((alias, tag) for tag, aliases in _INTEREST_ALIASES for alias in aliases), key=lambda x: (-len(x[0]), x[0])))

_STRONG_POS = re.compile(r"(?:特别|非常|十分|极其|超级|无比)(?:喜欢|热爱|爱)|最喜欢|很喜欢|超爱|很爱|热爱|挚爱|迷上|迷恋|沉迷|狂热|死忠|痴迷")
_POS = re.compile(r"喜欢|爱好|偏爱|热衷|钟情|爱玩|爱看|爱听|爱做|爱写|爱画|爱拼|爱研究|爱搞|爱吃|爱喝|挺爱|喜欢得")
_WEAK_POS = re.compile(r"有点喜欢|有些喜欢|挺感兴趣|感兴趣|有点兴趣|会一点")
_NEG = re.compile(r"不太喜欢|不是很喜欢|不喜欢|不爱|讨厌|反感|没(?:什么|有)?兴趣|不感兴趣|从不|几乎不|懒得|不再|不想(?:再)?")
_LOW = re.compile(r"偶尔才?|有时|难得|很少|不怎么|不常")
_OFTEN = re.compile(r"经常|常常|时常|每天|天天|总是|每晚|一有空就?|平时(?:常|也常|喜欢|爱)|周末(?:常|都|会|喜欢|爱)|常(?:玩|做|拼|看|听|画|写|跑|去|吃|聊)|(?:^|[，,、我地也都总经时])常$")
_SUFFIX_NEG = re.compile(r"不太喜欢|不喜欢|不爱|讨厌|反感|没兴趣|不感兴趣|提不起兴趣")
_SUFFIX_STRONG = re.compile(r"很喜欢|超爱|热爱|最爱|超级喜欢|迷上|沉迷|上头|入迷")
_SUFFIX_POS = re.compile(r"很(?:喜欢|爱|治愈|放松|开心|享受|满足|有趣|解压)|挺(?:喜欢|爱|开心|有趣|享受)|超(?:治愈|开心)|是我的最爱|会上瘾|让我(?:开心|放松|舒服)|真开心|太爽了|有意思")
_MODIFIABLE_TAGS = {"听歌", "看地图", "拍照"}
_SENTENCE_BREAK = re.compile(r"[。！？!?；;\n]")
_CLAUSE_BREAK = re.compile(r"[，,。！？!?；;\n]")


def _sentence_at(text: str, pos: int) -> tuple[int, int]:
    start = 0
    for m in _SENTENCE_BREAK.finditer(text, 0, pos):
        start = m.end()
    nxt = _SENTENCE_BREAK.search(text, pos)
    return start, nxt.start() if nxt else len(text)


def _best_marker(scope: str) -> Optional[tuple[str, int, int]]:
    found: list[tuple[str, int, int]] = []
    for kind, pattern in (("neg", _NEG), ("strong", _STRONG_POS), ("pos", _POS),
                          ("weak", _WEAK_POS), ("often", _OFTEN)):
        for m in pattern.finditer(scope):
            found.append((kind, m.start(), m.end()))
    if not found:
        return None
    kind, a, b = max(found, key=lambda x: (x[2], x[2] - x[1]))
    return kind, a, b


def _frequency_from(before: str, after_clause: str, marker_kind: str) -> str:
    tags: list[tuple[int, str]] = []
    for pattern, name in ((_LOW, "low"), (_OFTEN, "often")):
        for m in pattern.finditer(before):
            tags.append((m.end(), m.group(0) if name == "low" else "often"))
    for m in _LOW.finditer(after_clause):
        tags.append((len(before) + m.end(), m.group(0)))
    for m in _OFTEN.finditer(after_clause):
        tags.append((len(before) + m.end(), "often"))
    # after_clause 的位置偏移只为取“最后出现的频率线索”；范围在句内，不会用于强度。
    freq = None
    if tags:
        text = max(tags, key=lambda x: x[0])[1]
        if text == "often":
            freq = "often"
        elif text in ("偶尔", "偶尔才", "有时"):
            freq = "sometimes"
        elif text == "low":
            freq = "rarely"
        else:
            freq = "rarely"
    if marker_kind == "often":
        freq = "often"
    elif marker_kind == "low" and not tags:
        freq = "sometimes"
    return freq or "unknown"


def _evaluate_hit(text: str, pos: int, end: int, alias: str, tag: str) -> Optional[tuple[float, str, str]]:
    sb, se = _sentence_at(text, pos)
    before_all = text[sb:pos]
    after_all = text[end:se]
    last_break = -1
    for m in _CLAUSE_BREAK.finditer(before_all):
        last_break = m.end()
    immediate = before_all[last_break:] if last_break >= 0 else before_all
    after_clause = _CLAUSE_BREAK.split(after_all, 1)[0][:24]
    if _SUFFIX_NEG.search(after_clause):
        return None
    marker = _best_marker(immediate)
    from_fallback = False
    if marker is None:
        all_marker = _best_marker(before_all)
        if all_marker is not None:
            kind, a, b = all_marker
            global_a = sb + a
            if global_a >= sb + max(0, last_break):
                marker = all_marker
            elif not _SUFFIX_POS.search(after_clause) and not _SUFFIX_STRONG.search(after_clause):
                marker = all_marker
                from_fallback = True
    suffix_kind = None
    if _SUFFIX_STRONG.search(after_clause):
        suffix_kind = "strong"
    elif _SUFFIX_POS.search(after_clause):
        suffix_kind = "pos"
    if marker is not None and marker[0] == "neg":
        if from_fallback and suffix_kind:
            marker = None
        else:
            return None
    kind = marker[0] if marker is not None else ""
    if not kind and suffix_kind:
        kind = suffix_kind
    affinity = {"strong": 0.88, "pos": 0.72, "weak": 0.58, "often": 0.80, "low": 0.38}.get(kind, 0.48)
    before_clean = immediate if marker is not None and not from_fallback else before_all
    freq = _frequency_from(before_clean, after_clause, kind)
    if freq == "rarely":
        affinity = min(affinity, 0.38)
    elif freq == "often" and kind not in ("strong", "low", "neg"):
        affinity = max(affinity, 0.78)
    elif freq == "sometimes":
        affinity = min(affinity, 0.62)
    if kind == "low" and freq == "unknown":
        freq = "sometimes"
    note = _clean(text[sb:se], 120)
    return round(float(affinity), 2), freq, note


def _parse_interests(text: str) -> tuple[InterestHint, ...]:
    folded = text.casefold()
    hits: dict[str, list[tuple[int, int, str, str]]] = {}
    for alias, tag in _ALIAS_TO_TAG:
        needle = alias.casefold()
        if not needle:
            continue
        start = 0
        while True:
            pos = folded.find(needle, start)
            if pos < 0:
                break
            start = pos + max(1, len(needle))
            suffix = text[pos + len(alias): pos + len(alias) + 4]
            if suffix.startswith(("专业", "学院")):
                continue
            hits.setdefault(tag, []).append((pos, pos + len(alias), alias, tag))
    out: list[tuple[float, int, InterestHint]] = []
    for tag, rows in hits.items():
        best: Optional[tuple[float, str, str, int]] = None
        for pos, end, alias, _ in rows:
            judged = _evaluate_hit(text, pos, end, alias, tag)
            if judged is None:
                continue
            affinity, freq, note = judged
            if best is None or (affinity, -pos) > (best[0], -best[3]):
                best = (affinity, freq, note, pos)
        if best is not None:
            out.append((best[0], best[3], InterestHint(tag=tag, affinity=best[0], frequency=best[1], note=best[2])))
    out.sort(key=lambda row: (-row[0], row[1], row[2].tag))
    return tuple(row[2] for row in out)


_PROJECT_PAUSED = ("吃灰", "搁置", "烂尾", "停工", "没再动", "好久没拼", "很久没拼")
_PROJECT_ACTIVE = ("正在拼", "还在拼", "拼到一半", "拼了一半", "没拼完", "还没拼完", "做了一半", "半成品", "刚开工")
_PROJECT_DONE = ("已经拼完", "拼完了", "拼好了", "已经完成", "大功告成", "收工了")
_PROJECT_PLANNED = ("堆着", "没拆", "还没开封", "还没开始", "准备拼", "打算拼", "想拼", "想开始", "囤了")


def _project_status(text: str) -> str:
    active = any(x in text for x in _PROJECT_ACTIVE)
    if any(x in text for x in _PROJECT_PAUSED) and not any(x in text for x in ("正在拼", "还在拼")):
        return "paused"
    if active:
        return "in_progress"
    if any(x in text for x in _PROJECT_DONE):
        return "completed"
    if any(x in text for x in _PROJECT_PLANNED):
        return "planned"
    return ""


_MAJOR_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("计算机", ("计算机科学与技术", "计算机科学", "软件工程", "网络空间安全", "信息安全", "人工智能", "数据科学与大数据技术", "网络工程", "计算机", "软件", "编程")),
    ("数据科学", ("数据科学", "大数据")),
    ("数学", ("数学与应用数学", "信息与计算科学", "数学")),
    ("物理学", ("物理学", "物理")),
    ("化学", ("化学工程", "化学")),
    ("生物学", ("生物科学", "生物工程", "生物")),
    ("临床医学", ("临床医学", "口腔医学", "中医学", "医学影像", "护理学", "药学", "医学", "护理", "学医")),
    ("法学", ("法学", "法律")),
    ("金融学", ("金融学", "金融工程", "金融")),
    ("经济学", ("经济学", "经济")),
    ("会计学", ("会计学", "会计")),
    ("建筑学", ("建筑学", "城乡规划", "建筑")),
    ("土木工程", ("土木工程", "土木")),
    ("机械工程", ("机械工程", "机械设计", "机械")),
    ("电子信息", ("电子信息工程", "电子信息", "电子工程", "通信工程", "自动化", "电气工程")),
    ("汉语言文学", ("汉语言文学", "汉语言", "中文系", "中文")),
    ("新闻传播学", ("新闻传播学", "新闻传播", "新闻学", "传播学", "新闻")),
    ("外国语言文学", ("外国语言文学", "英语", "日语", "法语", "德语", "翻译", "外语")),
    ("心理学", ("应用心理学", "心理学", "心理")),
    ("教育学", ("教育学", "教育技术", "师范", "教育")),
    ("农学", ("农学", "农业工程", "园艺")),
    ("设计学", ("视觉传达设计", "工业设计", "环境设计", "设计学", "设计")),
    ("音乐", ("音乐学", "音乐表演", "音乐学院", "音乐")),
    ("美术", ("美术学", "美术学院", "美术")),
)
_MAJOR_LOOKUP = tuple(sorted(((alias, name) for name, aliases in _MAJOR_ALIASES for alias in aliases), key=lambda x: (-len(x[0]), x[0])))
_MAJOR_ASPIRATION = re.compile(r"想学|想读|想报|打算学|打算报|准备学|准备报|以后想|将来想|希望学|梦想(?:是|学)?|目标(?:是|专业是)?|计划学|要学|志愿(?:填|报|是)?|向往|心仪|感兴趣")
_MAJOR_CURRENT = re.compile(r"专业是|读的是|学的是|报的是|主修|就读于?|在读|正在读|目前读|现在读|本科读|本科学|在学|学医|读医")
_MAJOR_NEG = re.compile(r"(?:不太?|不想|不打算|不考虑|不报|不读|不愿|不准备|讨厌|不喜欢|没兴趣|没想过|没准备)(?:去|要|报|读|学|选)?\s*$")


# 仅用于首次建档的保守阶段判断。这些规则只读当前自有人设，不查看任何用户资料。
_STAGE_CLAUSE_SPLIT = re.compile(r"[，,。！？!?；;\r\n]+")
_STAGE_FUTURE = re.compile(r"梦想|理想|愿望|希望|向往|憧憬|立志|打算|预计|计划|准备|期待|盼望|将来|未来|以后|日后|有朝一日|总有一天|即将|马上|快要|将要|将会|明年|后年|报考|志愿|如果|假如|要是|万一|幻想|想象|可能|也许|或许|是否|要不要|考虑|想")
_STAGE_FUTURE_END = re.compile(r"(?:要|得|会)\s*$")
_STAGE_PAST = re.compile(r"曾经|曾是|以前|过去|之前|当年|小时候|那时|当初|去年|前年|上一年|上学期|原来(?:是|读|上)|曾是|曾是|毕业于|已经?毕业|从未|未曾|从没|上过|读过|念过")
_STAGE_NEGATION = re.compile(r"不是|并非|不算|不再是|不再|不属于|而不是|而非|没在读|没在上|没有在读|未在读|不读|不上|不当|不成为|不想|不要|不愿意?|不肯|不打算|不准备|不计划|不再读|不再上|(?:不|没|未|别|非)\s*$")
_STAGE_PAST_AFTER = re.compile(r"^\s*(?:的)?(?:已经?|也)?(?:毕业|工作|就业|退休|出来工作)")
_STAGE_OTHER_SUBJECT = re.compile(r"(?:姐姐|哥哥|弟弟|妹妹|妈妈|爸爸|母亲|父亲|爷爷|奶奶|外公|外婆|姥姥|姥爷|室友|朋友|同学|同事|女朋友|男朋友|老婆|老公)的?(?:现在|今年|目前|已经|一直|也|还|正|是|在读|读|上|念|考上|成为|当了|是一名|是一个|在)?(?:是|为|在读|读|上|念|考上|成了|成为|当了|在)?\s*(?:一名|一个|位|在读)?\s*$")
_STAGE_OCCUPATION_AFTER = re.compile(r"^(?:的)?(?:老师|教师|班主任|教练|导师|教授|辅导员)")

_STAGE_JUNIOR = re.compile(r"初中生(?!活|物|化|数|英|语|政|史|地)|(?:在读|正在读|正读|刚上|刚读|刚升入|升入|读|上|念)(?:的是)?(?:初中|初[一二三](?:年级)?|初[一二三]生)|(?:初中|初[一二三](?:年级)?)(?:在读|在读生|学生)|初[一二三](?:年级)?")
_STAGE_SENIOR = re.compile(r"高中生(?!活|物|化|数|英|语|政|史|地)|(?<![提增升最更])高[一二三](?!米|厘|分|倍|尺|丈|点|些|届|半)|(?:在读|正在读|正读|刚上|刚读|刚升入|升入|读|上|念)(?:的是)?高中|高中(?:在读|在读生|学生|阶段|时期|期间)")
_STAGE_COLLEGE = re.compile(r"大学生(?!活)|大学[一二三四]年级(?:生|学生)?|(?<![偌巨较很太不多庞])大[一二三四](?!统|些|点|样|倍|岁|间|块|条|张|件|个|半|码|届)|本科生|本科在读生?|(?<!副)本科(?:在读|学生)|(?:在读|在读生|正在读|正读|就读于?|读于|读|念|上)(?:的是)?(?:大学(?!专业|课程|教材|课本|书籍)|本科)|(?:在|正在|就读于?)(?:大学|本科)(?:读书|念书|学习|上学|就读|读)")


def _stage_signal_is_current(clause: str, start: int, end: int) -> bool:
    left = clause[max(0, start - 30):start]
    right = clause[end:end + 24]
    if (_STAGE_FUTURE.search(left) or _STAGE_FUTURE_END.search(left)
            or _STAGE_PAST.search(left) or _STAGE_NEGATION.search(left)):
        return False
    if _STAGE_PAST_AFTER.match(right) or _STAGE_OCCUPATION_AFTER.match(right):
        return False
    return not _STAGE_OTHER_SUBJECT.search(left)


def infer_stage(profile: Optional[PersonaProfile]) -> Optional[str]:
    """按人设明确线索推断新档初始学段：junior / senior / college / None。

    None 表示人设没给足依据（含只在向往大学、提及其他人的阶段），由调用方
    决定默认值；这不是对用户实时年龄或真实学籍的验证，也不修改任何存档。
    """
    if not isinstance(profile, PersonaProfile):
        return None
    summary = profile.summary if isinstance(profile.summary, str) else ""
    stages: set[str] = set()
    for clause in _STAGE_CLAUSE_SPLIT.split(summary):
        clause = clause.strip()
        if not clause:
            continue
        for stage, pattern in (("junior", _STAGE_JUNIOR), ("senior", _STAGE_SENIOR), ("college", _STAGE_COLLEGE)):
            if any(_stage_signal_is_current(clause, m.start(), m.end()) for m in pattern.finditer(clause)):
                stages.add(stage)
    if len(stages) == 1:
        return next(iter(stages))
    if stages:
        # 同一人设出现互相冲突的当前身份，宁可交给调用方的成熟度/默认策略。
        return None
    # 专业解析只将明确“在读/主修/专业是”等句式记为 current；向往不会走这里。
    if profile.major_status == "current":
        return "college"
    return None


def _parse_major(text: str) -> tuple[str, str]:
    candidates: list[tuple[int, int, str, str, bool]] = []
    occupied: list[tuple[int, int]] = []
    for alias, name in _MAJOR_LOOKUP:
        pos = 0
        while True:
            at = text.find(alias, pos)
            if at < 0:
                break
            pos = at + max(1, len(alias))
            if any(a <= at < b or a < at + len(alias) <= b for a, b in occupied):
                continue
            occupied.append((at, at + len(alias)))
            sb, se = _sentence_at(text, at)
            before = text[max(sb, at - 16):at]
            after = text[at + len(alias):min(se, at + len(alias) + 12)]
            # 更长的别名词已优先占用；若紧跟“专业/学院”，通常是专业语境。
            if _MAJOR_NEG.search(before):
                continue
            if after.startswith(("课", "考试")) and not _MAJOR_CURRENT.search(before):
                continue
            is_current = False
            is_asp = bool(_MAJOR_ASPIRATION.search(before))
            if not is_asp:
                if _MAJOR_CURRENT.search(before):
                    is_current = True
                elif after.startswith("专业") and re.search(r"(?:是|读|学|报|选)(?:的)?\s*$", before):
                    is_current = True
                elif after.startswith("专业") and not re.search(r"想|打算|准备|希望|以后|将来|志愿", before):
                    is_current = True
            if not (is_current or is_asp):
                continue
            candidates.append((at, len(alias), name, "current" if is_current else "aspiration", is_asp))
    if not candidates:
        return "", "unknown"
    current = [row for row in candidates if row[3] == "current"]
    chosen = min(current or candidates, key=lambda row: (row[0], -row[1]))
    return chosen[2], chosen[3]


_TRAITS = (
    "温柔", "善良", "活泼", "开朗", "外向", "内向", "安静", "慢热", "直率", "坦率",
    "真诚", "幽默", "风趣", "俏皮", "可爱", "毒舌", "犀利", "锐利", "傲娇", "高冷",
    "冷静", "理性", "感性", "乐观", "悲观", "敏感", "细腻", "细心", "耐心", "冲动",
    "随性", "懒散", "勤奋", "独立", "黏人", "粘人", "嘴硬心软", "心软", "坚强",
    "倔强", "固执", "好奇", "元气", "热情", "冷淡", "克制", "包容", "好强", "要强",
    "洒脱", "佛系", "话少", "话多", "碎碎念", "攻击性",
)


def _parse_traits(text: str) -> tuple[str, ...]:
    found: list[tuple[int, str]] = []
    for trait in _TRAITS:
        for m in re.finditer(re.escape(trait), text):
            prefix = text[max(0, m.start() - 3):m.start()]
            if re.search(r"(?:不|没|并不|不算|并非|没有|不太|不是)\s*$", prefix):
                continue
            found.append((m.start(), trait))
    found.sort()
    out: list[str] = []
    for _, trait in found:
        if trait not in out:
            out.append(trait)
    return tuple(out)


_STYLE_CUES = re.compile(r"说话|口吻|语气|表达|聊天|讲话|回复|口头禅|口癖|措辞|用词|常用语|爱用|不用emoji|不用表情|俏皮|幽默|毒舌|犀利|碎碎念|简短|简洁|直白|委婉|慢条斯理|阴阳怪气|撒娇|怼人|抬杠|话少|话多|活泼|温柔|高冷|傲娇|随性|语气词")
_PROMPT_STYLE_CUES = re.compile(r"简短|简洁|精炼|详细|语气|口吻|表达|用词|措辞|日常|口语|自然|浮夸|找话题|表情|emoji|温柔|俏皮|活泼|幽默|直接|坦率|认真|耐心|热情|冷静|慢条斯理|条理|分点|长话短说|说人话|生活化|正式")


def _style_clauses(text: str, limit: int = 3, cues: re.Pattern[str] = _STYLE_CUES) -> list[str]:
    out: list[str] = []
    for raw in re.split(r"[。！？!?；;\n]+", text):
        for clause in re.split(r"[，,]+", raw):
            cleaned = _clean(clause, 100)
            if len(cleaned) < 4 or not cues.search(cleaned):
                continue
            # 只摘表达线索，不把整句操作指令原样带入；去掉句首命令口吻。
            cleaned = re.sub(r"^(?:但是|但|同时|并且|而且|所以|因此|建议)?\s*(?:一定要|必须|应该|应当|请|要)?", "", cleaned).strip() or cleaned
            if cleaned not in out:
                out.append(cleaned)
            if len(out) >= limit:
                return out
    return out




def _parse_fields(fields: Mapping[str, Any], source: str) -> PersonaProfile:
    name = _field(fields, "name", 60)
    summary = _field(fields, "personality", 600)
    behavior = _field(fields, "behavior_style", 220)
    reply = _field(fields, "reply_style", 220)
    group_prompt = _field(fields, "group_chat_prompt", 1200)
    private_prompt = _field(fields, "private_chat_prompts", 1200)
    # 只从已配置的群聊/私聊提示词提取短表达线索，不回传操作指令原文。
    host_prompts = "\n".join(x for x in (group_prompt, private_prompt) if x)
    if not any((summary, behavior, reply, host_prompts)):
        return PersonaProfile(name=name, source=source)
    combined = "\n".join(x for x in (summary, behavior, reply) if x)
    interests = _parse_interests(combined)
    major, major_status = _parse_major(summary or combined)
    traits = _parse_traits(summary + "\n" + behavior)
    prompt_hints = tuple(_style_clauses(host_prompts, 4, _PROMPT_STYLE_CUES)) if host_prompts else ()
    styles: list[str] = []
    if behavior:
        styles.append(behavior)
    if reply and reply not in styles:
        styles.append(reply)
    if len(styles) < 3:
        for clause in _style_clauses(summary):
            if len(styles) >= 3:
                break
            if clause not in styles and not any(clause in old for old in styles):
                styles.append(clause)
    project: list[ProjectHint] = []
    for item in interests:
        if item.tag not in ("拼模型", "拼乐高"):
            continue
        status = _project_status(item.note)
        if status:
            project.append(ProjectHint(tag=item.tag, status=status, note=item.note))
    return PersonaProfile(
        name=name, summary=summary, source=source, interests=interests,
        major=major, major_status=major_status, personality_traits=traits,
        speaking_style=tuple(styles[:3]), behavior_style=behavior, reply_style=reply,
        project_hints=tuple(project), prompt_style_hints=prompt_hints,
    )


async def read_persona(plugin: Any, *, refresh: bool = False) -> PersonaProfile:
    """读取并缓存当前生效人设。任何读取失败都降级为空对象，不向外抛异常。"""
    ctx = _resolve_context(plugin)
    if ctx is None:
        return PersonaProfile()
    key = id(ctx)
    now = time.monotonic()
    if not refresh:
        cached = _PERSONA_CACHE.get(key)
        if cached is not None and cached[0] is ctx and now < cached[1]:
            _PERSONA_CACHE.move_to_end(key)
            return cached[2]
    source, fields = await _primary_profile(ctx)
    if not fields:
        source, fields = await _config_profile(ctx)
    profile = _parse_fields(fields, source) if (source and fields) else PersonaProfile()
    ttl = _PERSONA_CACHE_TTL if profile.available else 5.0
    _PERSONA_CACHE[key] = (ctx, now + ttl, profile)
    _PERSONA_CACHE.move_to_end(key)
    while len(_PERSONA_CACHE) > _PERSONA_CACHE_MAX:
        _PERSONA_CACHE.popitem(last=False)
    return profile


async def get_persona_context(plugin: Any, *, max_chars: int = 900, refresh: bool = False, student_stage: str = "senior") -> str:
    """公开入口：返回可直接拼进提示词的短人设段；不可用时返回空字符串。"""
    profile = await read_persona(plugin, refresh=refresh)
    return profile.prompt_supplement(max_chars=max_chars, student_stage=student_stage)


def clear_persona_cache() -> None:
    _PERSONA_CACHE.clear()
