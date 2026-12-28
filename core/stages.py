# -*- coding: utf-8 -*-
"""学段与专业：初中 / 高中 / 大学的稳定元数据。

只依赖 core.rng 的稳定哈希，不读系统随机、不依赖 PYTHONHASHSEED，
也不看性别字段。旧存档没有 stage 时统一回落到高中。
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

try:  # 包内导入
    from .rng import seed_int
except ImportError:  # 单测以插件目录为根
    from core.rng import seed_int


STAGE_JUNIOR = "junior"
STAGE_SENIOR = "senior"
STAGE_COLLEGE = "college"
STAGES: Tuple[str, ...] = (STAGE_JUNIOR, STAGE_SENIOR, STAGE_COLLEGE)

STAGE_LABELS: Dict[str, str] = {
    STAGE_JUNIOR: "初中",
    STAGE_SENIOR: "高中",
    STAGE_COLLEGE: "大学",
}

GRADE_LABELS: Dict[str, Tuple[str, ...]] = {
    STAGE_JUNIOR: ("初一", "初二", "初三"),
    STAGE_SENIOR: ("高一", "高二", "高三"),
    STAGE_COLLEGE: ("大一", "大二", "大三", "大四"),
}

_STAGE_ALIASES: Dict[str, str] = {
    "junior": STAGE_JUNIOR,
    "junior_high": STAGE_JUNIOR,
    "juniorhigh": STAGE_JUNIOR,
    "middle": STAGE_JUNIOR,
    "middle_school": STAGE_JUNIOR,
    "middleschool": STAGE_JUNIOR,
    "chuzhong": STAGE_JUNIOR,
    "初中": STAGE_JUNIOR,
    "中学生": STAGE_JUNIOR,
    "senior": STAGE_SENIOR,
    "senior_high": STAGE_SENIOR,
    "seniorhigh": STAGE_SENIOR,
    "high": STAGE_SENIOR,
    "high_school": STAGE_SENIOR,
    "highschool": STAGE_SENIOR,
    "gaozhong": STAGE_SENIOR,
    "高中": STAGE_SENIOR,
    "college": STAGE_COLLEGE,
    "university": STAGE_COLLEGE,
    "undergraduate": STAGE_COLLEGE,
    "daxue": STAGE_COLLEGE,
    "大学": STAGE_COLLEGE,
    "本科": STAGE_COLLEGE,
    "大学生": STAGE_COLLEGE,
}

#: 大学专业目录（文案使用完整规范名；按下拉展示顺序按大类聚排，下拉与种子随机共用此顺序）
MAJORS: Tuple[str, ...] = (
    # 信息类工科
    "计算机科学与技术",
    "软件工程",
    "数据科学与大数据技术",
    "电子信息工程",
    "电气工程及其自动化",
    "自动化",
    # 其他工科与建筑
    "机械工程",
    "土木工程",
    "建筑学",
    "环境工程",
    # 数理化生等理科
    "数学与应用数学",
    "物理学",
    "化学",
    "生物科学",
    "统计学",
    "天文学",
    # 医药类
    "临床医学",
    "口腔医学",
    "中医学",
    "护理学",
    "药学",
    # 文法、语言与传媒
    "汉语言文学",
    "新闻学",
    "英语",
    "日语",
    "法学",
    "哲学",
    "历史学",
    # 教育、心理与经管
    "教育学",
    "心理学",
    "金融学",
    "会计学",
    "工商管理",
    # 艺术与设计
    "视觉传达设计",
    "数字媒体艺术",
    "音乐学",
)

#: 人设关键词 -> 专业。长词/具体词放前面，避免「口腔医学」被「医学」抢走。
_MAJOR_KEYWORDS: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("口腔医学", "口腔", "牙医", "牙科"), "口腔医学"),
    (("心理学", "心理", "心理咨询"), "心理学"),
    (("护理学", "护理", "护士", "护生"), "护理学"),
    (("临床医学", "临床", "学医", "医生", "医学", "医学院"), "临床医学"),
    (("药学", "药剂", "制药"), "药学"),
    (("计算机", "编程", "程序员", "代码", "写代码", "人工智能", "算法", "游戏开发", "软件工程", "软件"), "计算机科学与技术"),
    (("电子信息", "电子工程", "电路", "芯片", "通信工程", "单片机"), "电子信息工程"),
    (("机械工程", "机械", "机器人", "工程图", "机电"), "机械工程"),
    (("建筑学", "建筑", "建筑设计"), "建筑学"),
    (("法学", "法律", "律师", "法考"), "法学"),
    (("汉语言文学", "汉语言", "中文系", "中文", "文学", "写作", "作家", "语文老师"), "汉语言文学"),
    (("新闻学", "新闻", "记者", "传媒", "采访", "自媒体"), "新闻学"),
    (("视觉传达", "视觉设计", "平面设计", "设计", "画画", "绘画", "插画", "美术生"), "视觉传达设计"),
    (("会计学", "会计", "财会", "做账", "审计"), "会计学"),
    (("金融学", "金融", "投资", "经济"), "金融学"),
    (("英语", "翻译", "外语", "英语系"), "英语"),
    (("化学", "化工", "实验室", "材料"), "化学"),
    (("数学与应用数学", "数学", "数理", "基础数学"), "数学与应用数学"),
    (("音乐学", "音乐", "唱歌", "吉他", "钢琴", "乐队", "作曲"), "音乐学"),
    (("天文学", "天文", "观星", "星空"), "天文学"),
    # 扩充专业方向：关键词避开与上方原有短词同位置冲突（如「电气工程及其自动化」不会输给尾部「自动化」因为位置更靠前）
    (("电气工程及其自动化", "电气工程", "电气"), "电气工程及其自动化"),
    (("土木工程", "土木", "结构工程"), "土木工程"),
    (("自动化", "控制工程", "自动控制"), "自动化"),
    (("数据科学与大数据技术", "数据科学", "大数据"), "数据科学与大数据技术"),
    (("物理学", "物理", "量子力学"), "物理学"),
    (("生物科学", "生物学", "生物"), "生物科学"),
    (("历史学", "历史系", "历史", "考古学"), "历史学"),
    (("哲学",), "哲学"),
    (("日语", "日语系", "日文"), "日语"),
    (("教育学", "师范"), "教育学"),
    (("工商管理", "企业管理", "商科"), "工商管理"),
    (("中医学", "中医"), "中医学"),
    (("数字媒体艺术", "数字媒体", "数媒"), "数字媒体艺术"),
    (("环境工程", "环境科学"), "环境工程"),
    (("统计学", "统计"), "统计学"),
)


def parse_stage(value: Any) -> Optional[str]:
    """识别显式学段别名；空值或脏值返回 None（供上层继续看别的候选字段）。"""
    if value is None:
        return None
    raw = getattr(value, "value", value)
    if not isinstance(raw, str):
        return None
    token = "_".join(raw.strip().lower().replace("-", " ").replace("_", " ").split())
    if not token:
        return None
    return _STAGE_ALIASES.get(token, _STAGE_ALIASES.get(token.replace("_", "")))


def normalize_stage(value: Any) -> str:
    """把任意旧值/别名收成 junior / senior / college；缺省与脏值回落到 senior。"""
    return parse_stage(value) or STAGE_SENIOR


def stage_of_state(state: Any) -> str:
    """从存档读出学段；没有学段字段的旧存档按高中运行。"""
    career = getattr(state, "career", None)
    candidates = [getattr(career, "stage", None) if career is not None else None,
                  getattr(state, "stage", None)]
    evolution = getattr(state, "evolution", None)
    if isinstance(evolution, dict):
        record = evolution.get("student_stage")
        candidates.append(record.get("stage") if isinstance(record, dict) else record)
    meta = getattr(state, "meta", None)
    if meta is not None:
        candidates.append(getattr(meta, "stage", None))
    for value in candidates:
        parsed = parse_stage(value)
        if parsed is not None:
            return parsed
    return STAGE_SENIOR


def stage_label(stage: Any) -> str:
    """学段中文名：初中 / 高中 / 大学。"""
    return STAGE_LABELS[normalize_stage(stage)]


def max_grade(stage: Any) -> int:
    return len(GRADE_LABELS[normalize_stage(stage)])


def grade_label(stage: Any, grade: Any = 1) -> str:
    """年级中文名：初一到初三、高一到高三、大一到大四；越界夹回该学段范围。"""
    st = normalize_stage(stage)
    labels = GRADE_LABELS[st]
    try:
        g = int(grade)
    except (TypeError, ValueError):
        g = 1
    g = max(1, min(len(labels), g))
    return labels[g - 1]


def is_college(stage: Any) -> bool:
    return normalize_stage(stage) == STAGE_COLLEGE


def is_junior(stage: Any) -> bool:
    return normalize_stage(stage) == STAGE_JUNIOR


def _persona_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return " ".join(str(x) for x in value if x is not None).lower()
    return str(value).lower()


def major_for(seed: Any, stage: Any, grade: Any = 1, persona_text: Any = "") -> str:
    """大学专业：人设关键词优先，否则按 (seed, stage, grade) 确定性抽取。

    - 非大学学段返回空串（初中/高中没有专业）。
    - 只看人设文本里的兴趣/方向关键词，不读取也不推断性别；
      同一组输入跨进程、跨重启都得到同一个专业。
    """
    st = normalize_stage(stage)
    if st != STAGE_COLLEGE:
        return ""
    text = _persona_text(persona_text)
    if text:
        best: Tuple[int, int, str] | None = None
        for order, (words, major) in enumerate(_MAJOR_KEYWORDS):
            positions = [text.find(w.lower()) for w in words if w and w.lower() in text]
            if not positions:
                continue
            pos = min(positions)
            # 先出现的人设关键词优先；同位置按更具体的词表顺序。
            cand = (pos, order, major)
            if best is None or cand[:2] < best[:2]:
                best = cand
        if best is not None:
            return best[2]
    try:
        g = int(grade)
    except (TypeError, ValueError):
        g = 1
    idx = seed_int("major", st, g, seed) % len(MAJORS)
    return MAJORS[idx]


__all__ = [
    "STAGE_JUNIOR", "STAGE_SENIOR", "STAGE_COLLEGE", "STAGES",
    "STAGE_LABELS", "GRADE_LABELS", "MAJORS",
    "parse_stage", "normalize_stage", "stage_label", "grade_label", "max_grade",
    "is_college", "is_junior", "major_for", "stage_of_state",
]
