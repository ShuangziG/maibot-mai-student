# -*- coding: utf-8 -*-
"""麦麦生活-可能是学生 · 数据契约（唯一真源）

所有持久化结构、事件结构都在这里定义。其它模块只允许 **导入** 本模块的类型，
不允许自己再定义一份。改字段必须同时改 SCHEMA_VERSION 与 migrate()。

设计约束：
1. 全部是纯 dataclass，不依赖宿主 SDK，便于单测与脱离插件运行。
2. to_dict() 产出只含 JSON 原生类型；from_dict() 对缺字段宽容（老存档能读）。
3. 数值一律软夹紧在 [0,1]（少数可到 -1..1），不做无限累加。
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

try:
    from .stages import normalize_stage as _normalize_stage
except ImportError:  # pragma: no cover
    from core.stages import normalize_stage as _normalize_stage

SCHEMA_VERSION = 1

# ---------------------------------------------------------------- 常量

SUBJECT_MAIN = ("语文", "数学", "英语")
SUBJECT_SCI = ("物理", "化学", "生物")
SUBJECT_HUM = ("政治", "历史", "地理")
SUBJECT_OTHER = ("体育", "音乐", "美术", "信息")
SUBJECTS_ALL = SUBJECT_MAIN + SUBJECT_SCI + SUBJECT_HUM + SUBJECT_OTHER

DIFFICULTY_EASY = "easy"
DIFFICULTY_NORMAL = "normal"
DIFFICULTY_HARD = "hard"
DIFFICULTIES = (DIFFICULTY_EASY, DIFFICULTY_NORMAL, DIFFICULTY_HARD)

DIFFICULTY_LABEL = {
    DIFFICULTY_EASY: "简单",
    DIFFICULTY_NORMAL: "普通",
    DIFFICULTY_HARD: "困难",
}

GRADE_LABEL = {1: "高一", 2: "高二", 3: "高三"}
TERM_LABEL = {1: "上", 2: "下"}  # 学期用 term = 1..6 表示 高一上..高三下

# ---------------------------------------------------------------- 性别与称谓
#
# 主角「麦麦」是**女高中生**。这件事不是文案偏好，是会落到数据上的设定：
# 全班 50 人的男女比例、跟男同学的亲近上限、第三人称一律用「她」。
# 所以性别是**数据字段**（Classmate.gender / NPCState.gender），不是散在模板里的字面量。

GENDER_FEMALE = "女"
GENDER_MALE = "男"
GENDERS = (GENDER_FEMALE, GENDER_MALE)

#: 主角的性别与第三人称称谓。别处要写「她」都从这里取，不要再硬编码一份。
SELF_GENDER = GENDER_FEMALE
SELF_PRONOUN = "她"

#: 性别 -> 第三人称。空串（未知）不在这张表里，由调用方用名字代替。
GENDER_PRONOUN = {GENDER_FEMALE: SELF_PRONOUN, GENDER_MALE: "他"}

#: 「用户」：MaiBot 语境里正在跟她说话的那个人（主人 / 对话对象）。
#: id 固定成 "user"，别的模块（WebUI、叙事层、事件）靠它稳定引用这一条关系。
USER_NPC_ID = "user"
USER_NPC_NAME = "你"
ROLE_USER = "用户"

#: 认性别：中文、英文、常见别名都收；认不出返回 default（默认「未知」）。
_GENDER_ALIASES = {
    "女": GENDER_FEMALE, "女生": GENDER_FEMALE, "女性": GENDER_FEMALE,
    "f": GENDER_FEMALE, "female": GENDER_FEMALE, "girl": GENDER_FEMALE,
    "男": GENDER_MALE, "男生": GENDER_MALE, "男性": GENDER_MALE,
    "m": GENDER_MALE, "male": GENDER_MALE, "boy": GENDER_MALE,
}


def normalize_gender(value: Any, default: str = "") -> str:
    """把各种写法收成「女」「男」或空串。老存档没有这个字段 → 空串，不猜。"""
    if isinstance(value, str):
        token = value.strip().lower()
        if token in _GENDER_ALIASES:
            return _GENDER_ALIASES[token]
    return default


def pronoun_of(gender: Any, default: str = "他") -> str:
    """第三人称。unknown 性别给 default——叙事层宁可写「同桌」也别写错人。"""
    return GENDER_PRONOUN.get(normalize_gender(gender), default)


def is_user_npc(npc: Any) -> bool:
    """这一条关系是不是「用户」。"""
    return str(getattr(npc, "id", "") or "") == USER_NPC_ID


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return lo
    if v != v:  # NaN
        return lo
    return max(lo, min(hi, v))


def _f(d: Dict[str, Any], k: str, default: float = 0.0) -> float:
    v = d.get(k, default)
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _s(d: Dict[str, Any], k: str, default: str = "") -> str:
    v = d.get(k, default)
    return v if isinstance(v, str) else (default if v is None else str(v))


def _i(d: Dict[str, Any], k: str, default: int = 0) -> int:
    v = d.get(k, default)
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _list(d: Dict[str, Any], k: str) -> list:
    v = d.get(k, [])
    return list(v) if isinstance(v, (list, tuple)) else []


def _dict(d: Dict[str, Any], k: str) -> dict:
    v = d.get(k, {})
    return dict(v) if isinstance(v, dict) else {}


def now_iso() -> str:
    """统一时间串：本地时区的 ISO（秒级），便于人看与排序。"""
    return datetime.now().replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- 状态

@dataclass
class Needs:
    """慢变量。sleep_debt 越高越欠睡；fatigue 疲劳；focus 专注；其余见名。"""
    sleep_debt: float = 0.20
    fatigue: float = 0.30
    hunger: float = 0.30
    stress: float = 0.30
    mood: float = 0.55
    health: float = 0.90
    money: float = 800.0   # 元，不是 0..1；= 一个月生活费，够撑到下个月 1 号
    focus: float = 0.55

    def to_dict(self) -> dict:
        return {k: round(float(v), 4) for k, v in asdict(self).items()}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Needs":
        d = d or {}
        n = cls(
            sleep_debt=_clamp(_f(d, "sleep_debt", 0.2)),
            fatigue=_clamp(_f(d, "fatigue", 0.3)),
            hunger=_clamp(_f(d, "hunger", 0.3)),
            stress=_clamp(_f(d, "stress", 0.3)),
            mood=_clamp(_f(d, "mood", 0.55)),
            health=_clamp(_f(d, "health", 0.9)),
            money=max(0.0, _f(d, "money", 800.0)),
            focus=_clamp(_f(d, "focus", 0.55)),
        )
        return n


@dataclass
class Vitae:
    """学业：能力 / 兴趣 / 情绪，都是按科目。情绪可负。"""
    ability: Dict[str, float] = field(default_factory=dict)
    interest: Dict[str, float] = field(default_factory=dict)
    emotion: Dict[str, float] = field(default_factory=dict)

    def ensure_all(self) -> None:
        for s in SUBJECTS_ALL:
            self.ability.setdefault(s, 0.45)
            self.interest.setdefault(s, 0.45)
            self.emotion.setdefault(s, 0.0)

    def to_dict(self) -> dict:
        return {
            "ability": {k: round(_clamp(v), 4) for k, v in self.ability.items()},
            "interest": {k: round(_clamp(v), 4) for k, v in self.interest.items()},
            "emotion": {k: round(_clamp(v, -1.0, 1.0), 4) for k, v in self.emotion.items()},
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Vitae":
        d = d or {}
        def conv(m: Dict[str, Any], lo: float, hi: float, default: float) -> Dict[str, float]:
            return {str(k): _clamp(_f({"_": v}, "_", default), lo, hi) for k, v in (m or {}).items()}
        v = cls(
            ability=conv(_dict(d, "ability"), 0.0, 1.0, 0.45),
            interest=conv(_dict(d, "interest"), 0.0, 1.0, 0.45),
            emotion=conv(_dict(d, "emotion"), -1.0, 1.0, 0.0),
        )
        v.ensure_all()
        return v

    def avg_emotion(self, subjects) -> float:
        vals = [self.emotion.get(s, 0.0) for s in subjects]
        return sum(vals) / len(vals) if vals else 0.0


@dataclass
class SelfState:
    """自我：标签（人格闭环）、声誉（按 NPC/群体）、自我评价、暗恋对象。"""
    tags: List[str] = field(default_factory=list)
    reputation: Dict[str, float] = field(default_factory=dict)
    self_image: float = 0.50
    crush: Optional[str] = None
    nickname: str = "麦麦"
    #: 兴趣标签 -> 强度 0..1（"看小说", "画画", "打篮球"…）。会随时间演化，见 sim/evolution.py
    interests: Dict[str, float] = field(default_factory=dict)

    def add_tag(self, tag: str) -> bool:
        if tag and tag not in self.tags:
            self.tags.append(tag)
            return True
        return False

    def to_dict(self) -> dict:
        return {
            "tags": list(self.tags),
            "reputation": {k: round(_clamp(v, -1.0, 1.0), 4) for k, v in self.reputation.items()},
            "self_image": round(_clamp(self.self_image), 4),
            "crush": self.crush,
            "nickname": self.nickname,
            "interests": {str(k): round(_clamp(v), 4) for k, v in self.interests.items()},
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "SelfState":
        d = d or {}
        rep = {str(k): _clamp(_f({"_": v}, "_", 0.0), -1.0, 1.0)
               for k, v in _dict(d, "reputation").items()}
        crush = d.get("crush")
        return cls(
            tags=[str(t) for t in _list(d, "tags")],
            reputation=rep,
            self_image=_clamp(_f(d, "self_image", 0.5)),
            crush=crush if isinstance(crush, str) and crush else None,
            nickname=_s(d, "nickname", "麦麦") or "麦麦",
            interests={str(k): _clamp(_f({"_": v}, "_", 0.0))
                       for k, v in _dict(d, "interests").items()},
        )

    def bump_interest(self, tag: str, delta: float, lo: float = 0.0, hi: float = 1.0) -> float:
        """给某个兴趣加一笔（可为负）。返回新强度。"""
        if not tag:
            return 0.0
        cur = float(self.interests.get(tag, 0.0))
        new = max(lo, min(hi, cur + float(delta)))
        self.interests[tag] = new
        return new

    def top_interests(self, n: int = 3) -> List[tuple]:
        """最强的几个兴趣（用于叙事与回引）。"""
        items = sorted(self.interests.items(), key=lambda kv: -kv[1])
        return [(k, v) for k, v in items[:max(0, n)] if v > 0]


@dataclass
class NPCState:
    """关系网节点。debt>0 = 我欠他；grudge 记恨；favor 偏爱。

    gender 是后加的 Optional 字段（老存档没有 → 空串「未知」）：
    主角是女生，跟男同学的距离要压住，所以挑人、给亲近度上限都要看它。
    """
    id: str
    name: str
    role: str = "同学"
    gender: str = ""           # 女/男/空（未知）。见 normalize_gender()
    closeness: float = 0.4
    debt: float = 0.0
    grudge: float = 0.0
    favor: float = 0.0
    memory: List[str] = field(default_factory=list)   # 一句话往事
    last_interact: str = ""
    conflict_level: int = 0    # 0 平和 / 1 别扭 / 2 冷战 / 3 摊牌

    @property
    def is_user(self) -> bool:
        """是不是「用户」这一条（id 固定为 "user"）。"""
        return str(self.id or "") == USER_NPC_ID

    def touch(self, note: str, limit: int = 8) -> None:
        if note:
            self.memory.append(note)
            if len(self.memory) > limit:
                del self.memory[: len(self.memory) - limit]
        self.last_interact = now_iso()

    def to_dict(self) -> dict:
        return {
            "id": self.id, "name": self.name, "role": self.role,
            "gender": self.gender,
            "closeness": round(_clamp(self.closeness), 4),
            "debt": round(_clamp(self.debt), 4),
            "grudge": round(_clamp(self.grudge), 4),
            "favor": round(_clamp(self.favor), 4),
            "memory": list(self.memory),
            "last_interact": self.last_interact,
            "conflict_level": int(max(0, min(3, self.conflict_level))),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "NPCState":
        d = d or {}
        return cls(
            id=_s(d, "id", "npc"),
            name=_s(d, "name", "同学"),
            role=_s(d, "role", "同学"),
            gender=normalize_gender(d.get("gender")),
            closeness=_clamp(_f(d, "closeness", 0.4)),
            debt=_clamp(_f(d, "debt", 0.0)),
            grudge=_clamp(_f(d, "grudge", 0.0)),
            favor=_clamp(_f(d, "favor", 0.0)),
            memory=[str(x) for x in _list(d, "memory")][-8:],
            last_interact=_s(d, "last_interact", ""),
            conflict_level=int(max(0, min(3, _i(d, "conflict_level", 0)))),
        )


@dataclass
class Classmate:
    """同班同学。学号开局随机定死，扫除轮值按学号走。"""

    seat_no: int = 0            # 学号 1..50
    name: str = ""
    role: str = "同学"          # 班长/学习委员/生活委员/科代表/网管/搞笑担当/同学
    gender: str = ""            # 女/男/空（老存档未知）。见 normalize_gender()
    subject: str = ""           # 科代表对应的科目，其余为空
    ability: float = 0.45       # 学科水平（科代表可能很菜，也可能是偏科战神）
    style: str = ""             # 网管: quiet/showoff；搞笑担当: humor；空=普通人
    closeness: float = 0.30     # 与"我"的亲近度
    note: str = ""              # 一句人设，给叙事用

    def to_dict(self) -> dict:
        return {
            "seat_no": int(self.seat_no), "name": self.name, "role": self.role,
            "gender": self.gender,
            "subject": self.subject, "ability": round(_clamp(self.ability), 3),
            "style": self.style, "closeness": round(_clamp(self.closeness), 3),
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Classmate":
        d = d or {}
        return cls(
            seat_no=_i(d, "seat_no"),
            name=_s(d, "name", "同学"),
            role=_s(d, "role", "同学"),
            gender=normalize_gender(d.get("gender")),
            subject=_s(d, "subject", ""),
            ability=_clamp(_f(d, "ability", 0.45)),
            style=_s(d, "style", ""),
            closeness=_clamp(_f(d, "closeness", 0.3)),
            note=_s(d, "note", ""),
        )


@dataclass
class RuleState:
    """校规硬约束的计数与状态。"""
    late_count: int = 0
    absent_count: int = 0
    violation_count: int = 0
    phone_caught: int = 0
    teacher_talks: int = 0
    last_talk_at: str = ""
    last_rank: int = 0
    best_rank: int = 0
    worst_rank: int = 0

    def to_dict(self) -> dict:
        return {k: (v if isinstance(v, str) else int(v)) for k, v in asdict(self).items()}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "RuleState":
        d = d or {}
        return cls(
            late_count=_i(d, "late_count"),
            absent_count=_i(d, "absent_count"),
            violation_count=_i(d, "violation_count"),
            phone_caught=_i(d, "phone_caught"),
            teacher_talks=_i(d, "teacher_talks"),
            last_talk_at=_s(d, "last_talk_at"),
            last_rank=_i(d, "last_rank"),
            best_rank=_i(d, "best_rank"),
            worst_rank=_i(d, "worst_rank"),
        )


@dataclass
class Career:
    """生涯时间线：周次、第几天、学期。"""
    stage: str = "senior"
    major: str = ""
    grade: int = 1
    term: int = 1            # 1..6
    week_no: int = 1
    day_no: int = 1          # 本学期第几个教学日（含周末在内按自然日算）
    semester_start: str = "" # 本学期第一个周一的日期 YYYY-MM-DD
    total_weeks: int = 20

    @property
    def label(self) -> str:
        try:
            from .stages import grade_label
            grade = grade_label(self.stage, self.grade)
        except Exception:  # 旧模块单独加载时仍可读
            grade = GRADE_LABEL.get(self.grade, "高一")
        return f"{grade}{TERM_LABEL.get((self.term - 1) % 2 + 1, '上')}"

    def to_dict(self) -> dict:
        return {
            "stage": self.stage, "major": self.major,
            "grade": int(self.grade), "term": int(self.term),
            "week_no": int(self.week_no), "day_no": int(self.day_no),
            "semester_start": self.semester_start, "total_weeks": int(self.total_weeks),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Career":
        d = d or {}
        try:
            from .stages import max_grade, normalize_stage
            stage = normalize_stage(d.get("stage"))
            top = max_grade(stage)
        except Exception:
            stage, top = "senior", 3
        return cls(
            stage=stage, major=_s(d, "major", "") if stage == "college" else "",
            grade=max(1, min(top, _i(d, "grade", 1))),
            term=max(1, min(6, _i(d, "term", 1))),
            week_no=max(1, _i(d, "week_no", 1)),
            day_no=max(1, _i(d, "day_no", 1)),
            semester_start=_s(d, "semester_start", ""),
            total_weeks=max(1, _i(d, "total_weeks", 20)),
        )


@dataclass
class WorldMeta:
    seed: int = 0
    difficulty: str = DIFFICULTY_NORMAL
    stage: str = "senior"
    major: str = ""
    created_at: str = ""
    last_tick: str = ""
    enabled: bool = True
    origin: str = "catch_up"   # 记录上一轮推进是谁触发的，便于排障

    def to_dict(self) -> dict:
        return {
            "seed": int(self.seed),
            "difficulty": self.difficulty,
            "stage": self.stage, "major": self.major,
            "created_at": self.created_at,
            "last_tick": self.last_tick,
            "enabled": bool(self.enabled),
            "origin": self.origin,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "WorldMeta":
        d = d or {}
        diff = _s(d, "difficulty", DIFFICULTY_NORMAL)
        if diff not in DIFFICULTIES:
            diff = DIFFICULTY_NORMAL
        return cls(
            seed=_i(d, "seed", 0),
            difficulty=diff,
            stage=_normalize_stage(d.get("stage")),
            major=_s(d, "major", ""),
            created_at=_s(d, "created_at", ""),
            last_tick=_s(d, "last_tick", ""),
            enabled=bool(d.get("enabled", True)),
            origin=_s(d, "origin", "catch_up"),
        )


@dataclass
class MemoryEntry:
    """一条回忆。既是事件留痕，也是日后可被回引的素材。"""
    id: str
    at: str                 # ISO
    slot: str = ""
    kind: str = "生活"      # 课堂/人际/学业/制度/生活/身体/关系
    valence: float = 0.0    # -1..1
    text: str = ""
    tags: List[str] = field(default_factory=list)
    actors: List[str] = field(default_factory=list)
    body: Dict[str, float] = field(default_factory=dict)
    recall_count: int = 0
    pinned: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id, "at": self.at, "slot": self.slot, "kind": self.kind,
            "valence": round(_clamp(self.valence, -1.0, 1.0), 4),
            "text": self.text, "tags": list(self.tags), "actors": list(self.actors),
            "body": {k: round(float(v), 3) for k, v in self.body.items()},
            "recall_count": int(self.recall_count), "pinned": bool(self.pinned),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "MemoryEntry":
        d = d or {}
        return cls(
            id=_s(d, "id", ""),
            at=_s(d, "at", ""),
            slot=_s(d, "slot", ""),
            kind=_s(d, "kind", "生活"),
            valence=_clamp(_f(d, "valence", 0.0), -1.0, 1.0),
            text=_s(d, "text", ""),
            tags=[str(t) for t in _list(d, "tags")],
            actors=[str(a) for a in _list(d, "actors")],
            body={str(k): _f({"_": v}, "_", 0.0) for k, v in _dict(d, "body").items()},
            recall_count=_i(d, "recall_count"),
            pinned=bool(d.get("pinned", False)),
        )


@dataclass
class ExamResult:
    at: str
    name: str
    scores: Dict[str, float] = field(default_factory=dict)
    total: float = 0.0
    rank: int = 0
    rank_delta: int = 0
    class_rank: int = 0

    def to_dict(self) -> dict:
        return {
            "at": self.at, "name": self.name,
            "scores": {k: round(float(v), 1) for k, v in self.scores.items()},
            "total": round(float(self.total), 1),
            "rank": int(self.rank), "rank_delta": int(self.rank_delta),
            "class_rank": int(self.class_rank),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ExamResult":
        d = d or {}
        return cls(
            at=_s(d, "at", ""),
            name=_s(d, "name", "月考"),
            scores={str(k): _f({"_": v}, "_", 0.0) for k, v in _dict(d, "scores").items()},
            total=_f(d, "total", 0.0),
            rank=_i(d, "rank"),
            rank_delta=_i(d, "rank_delta"),
            class_rank=_i(d, "class_rank"),
        )


@dataclass
class PendingChain:
    """进行中的多天事件链（例如「想买鞋→下单→吃泡面→跟朋友借」）。"""
    id: str
    kind: str
    step: int = 0
    start_date: str = ""      # YYYY-MM-DD
    data: Dict[str, Any] = field(default_factory=dict)
    actors: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "kind": self.kind, "step": int(self.step),
            "start_date": self.start_date, "data": dict(self.data),
            "actors": list(self.actors),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "PendingChain":
        d = d or {}
        data = _dict(d, "data")
        return cls(
            id=_s(d, "id", "chain"),
            kind=_s(d, "kind", "misc"),
            step=_i(d, "step"),
            start_date=_s(d, "start_date", ""),
            data=data,
            actors=[str(a) for a in _list(d, "actors")],
        )


# ---------------------------------------------------------------- 根状态

@dataclass
class WorldState:
    schema_version: int = SCHEMA_VERSION
    meta: WorldMeta = field(default_factory=WorldMeta)
    career: Career = field(default_factory=Career)
    vitae: Vitae = field(default_factory=Vitae)
    needs: Needs = field(default_factory=Needs)
    self_state: SelfState = field(default_factory=SelfState)
    rules: RuleState = field(default_factory=RuleState)
    npcs: List[NPCState] = field(default_factory=list)
    #: 全班 50 人（含我）。学号与职务开局定死，见 sim/klass.py
    klass: List[Classmate] = field(default_factory=list)
    #: 演化层的记账（兴趣萌芽冷却、偏科形成标记等），结构由 sim/evolution.py 定义
    evolution: Dict[str, Any] = field(default_factory=dict)
    memory: List[MemoryEntry] = field(default_factory=list)
    exams: List[ExamResult] = field(default_factory=list)
    chains: List[PendingChain] = field(default_factory=list)
    # 运行时附加：最近事件（不长期持久化，留最近 40 条给 WebUI）
    recent: List[Dict[str, Any]] = field(default_factory=list)

    # --- 便捷访问
    def npc(self, npc_id: str) -> Optional[NPCState]:
        for n in self.npcs:
            if n.id == npc_id:
                return n
        return None

    def add_memory(self, entry: MemoryEntry, cap: int = 3000) -> MemoryEntry:
        self.memory.append(entry)
        if len(self.memory) > cap:
            # 保留 pinned 与最近，其余丢弃最老的普通条目
            pinned = [m for m in self.memory if m.pinned]
            others = [m for m in self.memory if not m.pinned]
            others = others[-(cap - len(pinned)):]
            self.memory = sorted(pinned + others, key=lambda m: m.at)
        return entry

    def push_recent(self, ev: Dict[str, Any], cap: int = 40) -> None:
        self.recent.append(ev)
        if len(self.recent) > cap:
            del self.recent[: len(self.recent) - cap]

    # --- 序列化
    def to_dict(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            "meta": self.meta.to_dict(),
            "career": self.career.to_dict(),
            "vitae": self.vitae.to_dict(),
            "needs": self.needs.to_dict(),
            "self": self.self_state.to_dict(),
            "rules": self.rules.to_dict(),
            "npcs": [n.to_dict() for n in self.npcs],
            "klass": [c.to_dict() for c in self.klass],
            "evolution": dict(self.evolution),
            "memory": [m.to_dict() for m in self.memory],
            "exams": [e.to_dict() for e in self.exams],
            "chains": [c.to_dict() for c in self.chains],
            "recent": list(self.recent),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "WorldState":
        d = d or {}
        st = cls()
        st.meta = WorldMeta.from_dict(_dict(d, "meta"))
        st.career = Career.from_dict(_dict(d, "career"))
        st.vitae = Vitae.from_dict(_dict(d, "vitae"))
        st.needs = Needs.from_dict(_dict(d, "needs"))
        st.self_state = SelfState.from_dict(_dict(d, "self"))
        st.rules = RuleState.from_dict(_dict(d, "rules"))
        st.npcs = [NPCState.from_dict(x) for x in _list(d, "npcs") if isinstance(x, dict)]
        st.klass = [Classmate.from_dict(x) for x in _list(d, "klass") if isinstance(x, dict)]
        st.evolution = _dict(d, "evolution")
        st.memory = [MemoryEntry.from_dict(x) for x in _list(d, "memory") if isinstance(x, dict)]
        st.exams = [ExamResult.from_dict(x) for x in _list(d, "exams") if isinstance(x, dict)]
        st.chains = [PendingChain.from_dict(x) for x in _list(d, "chains") if isinstance(x, dict)]
        st.recent = [x for x in _list(d, "recent") if isinstance(x, dict)]
        st = migrate(st, _i(d, "schema_version", SCHEMA_VERSION))
        return st


# ---------------------------------------------------------------- 迁移

def migrate(state: WorldState, from_version: int) -> WorldState:
    """老存档逐步升到当前版本。初版只有 v1，留好钩子。"""
    v = int(from_version or SCHEMA_VERSION)
    if v > SCHEMA_VERSION:
        # 未来版本的存档：尽力读，缺的字段用默认
        v = SCHEMA_VERSION
    # v0 -> v1：占位，未来在此追加
    state.schema_version = SCHEMA_VERSION
    state.vitae.ensure_all()
    return state


# ---------------------------------------------------------------- 事件（瞬时）

@dataclass
class LifeEvent:
    """引擎产出的瞬时事件。落库时转成 MemoryEntry。"""
    at: str
    slot: str
    kind: str = "生活"
    subject: Optional[str] = None
    actors: List[str] = field(default_factory=list)
    valence: float = 0.0
    text: str = ""
    tags: List[str] = field(default_factory=list)
    meta: Dict[str, Any] = field(default_factory=dict)
    weight: float = 1.0    # 1.0=普通，>1 值得单独说，<1 可合并

    def to_memory(self, mid: str, body: Dict[str, float]) -> MemoryEntry:
        return MemoryEntry(
            id=mid, at=self.at, slot=self.slot, kind=self.kind,
            valence=self.valence, text=self.text,
            tags=list(self.tags), actors=list(self.actors), body=dict(body),
        )

    def to_dict(self) -> dict:
        return {
            "at": self.at, "slot": self.slot, "kind": self.kind,
            "subject": self.subject, "actors": list(self.actors),
            "valence": round(float(self.valence), 3), "text": self.text,
            "tags": list(self.tags), "weight": round(float(self.weight), 2),
        }


__all__ = [
    "SCHEMA_VERSION", "SUBJECT_MAIN", "SUBJECT_SCI", "SUBJECT_HUM", "SUBJECT_OTHER",
    "SUBJECTS_ALL", "DIFFICULTIES", "DIFFICULTY_EASY", "DIFFICULTY_NORMAL",
    "DIFFICULTY_HARD", "DIFFICULTY_LABEL", "GRADE_LABEL", "TERM_LABEL",
    "GENDER_FEMALE", "GENDER_MALE", "GENDERS", "SELF_GENDER", "SELF_PRONOUN",
    "GENDER_PRONOUN", "USER_NPC_ID", "USER_NPC_NAME", "ROLE_USER",
    "normalize_gender", "pronoun_of", "is_user_npc",
    "Needs", "Vitae", "SelfState", "NPCState", "Classmate", "RuleState", "Career", "WorldMeta",
    "MemoryEntry", "ExamResult", "PendingChain", "WorldState", "LifeEvent",
    "now_iso", "migrate",
]
