# -*- coding: utf-8 -*-
"""叙事层：把 Beat 壳交给 LLM，写成「这一节到底发生了什么」。

和 voice/narration.py 的分工（两个文件很容易搞混，先分清）：

- narration.polish()：事件**已经**有了事实（科目/分数/人名/时间），LLM 只换措辞，
  所以它的守卫是「不许改既有事实」；
- 本模块 narrate()：事件**还没有**事实，只有一个判定壳（有异常、强度、方向、
  在场的人、她的读数），LLM 要把「发生了什么」编出来——所以守卫反过来：
  **不许新增事实**（不许编人名、不许改科目、不许写分数、不许挪时段）。

两条共同底线：
1. 永不抛异常。模型挂了、超时、跑题、返回 JSON，最差等于走模板。
2. 模板永远先能出话。fallback() 是这一步的兜底句，也决定了「平淡」那一半的写法。

丰富模式开关由宿主（config 的 llm 节）传入 enabled；关掉就整批走 fallback，
一次模型都不敲。
"""
from __future__ import annotations

import asyncio
import inspect
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

try:  # 插件里按宿主的方式导入
    from core.beats import ANOMALY_NONE, GENERIC_ROLES, Beat
    from core.models import SELF_GENDER, SELF_PRONOUN, SUBJECTS_ALL
    from core.rng import rng_for
    from voice.templates import detect_scene as _detect_scene
except ImportError:  # 作为包被间接导入时退回相对导入
    from ..core.beats import ANOMALY_NONE, GENERIC_ROLES, Beat  # type: ignore[no-redef]
    from ..core.models import SELF_GENDER, SELF_PRONOUN, SUBJECTS_ALL  # type: ignore[no-redef]
    from ..core.rng import rng_for  # type: ignore[no-redef]
    from .templates import detect_scene as _detect_scene  # type: ignore[no-redef]

__all__ = [
    "narrate", "build_prompt", "fallback", "TASK_NAME", "PROMPT_BAN",
    "ANOMALY_LABEL", "ANOMALY_HINTS", "count_calls", "SELF_PRONOUN", "SELF_GENDER",
]

#: 交给宿主的任务名。宿主的模型分流按这个名字走（便宜模型足够）。
TASK_NAME = "student_beat_narrate"

#: 一节的正文长度上限（字）。超过几乎一定是模型在解释或者编故事。
MAX_CHARS = 120
MIN_CHARS = 6
MAX_SENTENCES = 2

_FENCE = chr(96) * 3
#: 出现这些符号基本就是 Markdown / 代码块混进来了（反引号用 chr 拼，不在源码里出现）
_MARKUP_CHARS = ("*", "#", ">", "|", chr(96))

#: 「模型没在干活」的信号：命中任何一条就当这次没成功。
PROMPT_BAN = (
    "抱歉", "对不起", "无法", "作为AI", "作为一个", "语言模型", "我不能",
    "以下是", "下面是", "输出：", "答案：", "改写：", "示例：", _FENCE,
    "json", "JSON", "prompt", "Prompt", "system", "assistant",
)

_LEAD_LABELS = ("改写：", "改写:", "句子：", "句子:", "输出：", "输出:",
                "答案：", "答案:", "结果：", "结果:", "正文：", "正文:",
                "这一节：", "这一节:", "旁白：", "旁白:", "- ", "* ")
_WRAP_PAIRS = (("“", "”"), ('"', '"'), ("「", "」"), ("『", "』"), ("'", "'"))

_NUM_RE = re.compile(r"[0-9]+(?:[.][0-9]+)?")
_LATIN_RE = re.compile(r"[A-Za-z]{3,}")
_SENT_SPLIT_RE = re.compile(r"[^。！？!?…；;]+[。！？!?…；;]?")

#: 时段词 -> 它所属的「性质」。用来拦「把正课写成晚自习」这类挪时间。
_SLOT_WORDS: Dict[str, str] = {
    "早读": "早读", "晚读": "晚读", "早自习": "早读", "午休": "午休",
    "晚自习": "晚自习", "自习": "自习", "大课间": "跑操", "跑操": "跑操",
    "做操": "跑操", "班会": "班会", "大扫除": "大扫除", "扫除": "值日扫除",
    "值日": "值日扫除", "课间": "课间", "午睡": "午休",
}

#: 异常类型 -> 给模型的中文标签（只解释「是哪一类事」，不写具体情节）。
ANOMALY_LABEL: Dict[str, str] = {
    ANOMALY_NONE: "没有特别的事",
    "doze": "犯困/打瞌睡",
    "lost_focus": "走神",
    "burst_out": "憋不住出声/插了一句",
    "phone": "摸手机",
    "quiz": "随堂小测/突击提问",
    "teacher_talk": "被老师点到/课后说两句",
    "humor_break": "有人把课堂气氛带跑",
    "equipment_fail": "设备/投影/电脑出问题",
    "group_work": "小组活动/分工",
    "sports_event": "跑操或体育课的集体活动",
    "period_cramp": "生理期不舒服",
    "low_blood_sugar": "没吃好、低血糖",
}

#: 每类异常允许的「走向」提示。**写方向，不写情节**——
#: 情节是模型的事，这里只把它拽到正确的真实感上（教室、同学、老师、具体动作）。
ANOMALY_HINTS: Dict[str, Tuple[str, ...]] = {
    ANOMALY_NONE: ("可以把这一节写得很快，一带而过", "突出「什么都没发生」也可以是一种信息"),
    "doze": ("写身体感受：眼皮、手里的笔、黑板上的字", "别写成「睡了一整节」，改成「撑到下课前一下」"),
    "lost_focus": ("写她在想什么实事（作业、饭、某个人的话）", "写眼神落在哪：窗玻璃、秒针、后桌的橡皮"),
    "burst_out": ("写一个具体的、很小的声音事故", "别写成全班哄堂大笑，写她自己憋不住"),
    "phone": ("写动作：兜里震了一下、掏出来又塞回去", "别写聊天内容，写她怕被看见的那个瞬间"),
    "quiz": ("写题目发下来那一下，写她做不出来的具体一步", "不要写分数、名次、多少分"),
    "teacher_talk": ("写老师说的那一句原话方向，不写老师的训话全文", "写她站起来的动作和坐下后的手"),
    "humor_break": ("写出声的人做了个什么动作（不是段子原文）", "写周围人的反应，笑完怎么收回来"),
    "equipment_fail": ("写设备和课被打断的那几分钟", "别写技术细节，写等的那几分钟大家干什么"),
    "group_work": ("写分工时谁拿了什么活儿", "写她跟谁一组、说了什么一句话"),
    "sports_event": ("写身体感受：喘、腿软、队列里前后的人", "别写成运动会，写这一次跑操的某一段"),
    "period_cramp": ("写她怎么忍着、有没有开口跟谁说", "别写得夸张，写她把外套盖在腿上这类小动作"),
    "low_blood_sugar": ("写字在抖、眼前发白、找点吃的", "写她怎么撑到下课"),
}


# ================================================================ 一、模板兜底
# 文风对齐 voice/templates.py：口语、短句、具体到动作与物件、不写书面语、
# 不用网络烂梗、每句不感叹。fallback 是「平淡」那一半的正式文本，
# 不是错误占位符 —— 所以它得自己像话。
#
# 两条硬要求（主管实测踩过的坑）：
# 1. **场景只有一个真源**：早读的兜底句跑到晚自习去，是因为这里另写了一份
#    时段映射。现在一律调 templates.detect_scene，本模块只负责「场景名 -> 兜底桶」
#    这一层归桶，不负责判定。
# 2. **每句都要有信息**：「时间过得比想得快」这类只报时间的话等于没写。
#    上游已经用 core.beats.has_content 把没有内容的时段闸掉了；这里再兜一次底，
#    每句必须落在一个具体动作或物件上。


@dataclass(frozen=True)
class _SceneProbe:
    """templates.detect_scene 的最小输入：它只按这几个字段判场景。"""

    slot: str = ""
    kind: str = ""
    subject: Optional[str] = None
    text: str = ""
    actors: Tuple[str, ...] = ()
    tags: Tuple[str, ...] = ()
    meta: Dict[str, Any] = field(default_factory=dict)


#: detect_scene 的场景名 -> 兜底桶。只归桶，不判定（判定归 templates）。
_SCENE_BUCKET: Dict[str, str] = {
    "morning_read": "morning_read",
    "evening_study": "evening_study",
    "big_break": "sports",
    "pe": "sports",
    "break": "break",
    "lunch_good": "meal",
    "lunch_ok": "meal",
    "lunch_bad": "meal",
    "noon_rest": "nap",
    "dorm_talk": "dorm",
}

#: 每个桶的「什么都没发生」句。**每句都带一个具体动作或物件。**
_SCENE_LINES: Dict[str, Tuple[str, ...]] = {
    "morning_read": (
        "早读铃响之前教室里还在背书，我把书翻到第四单元。",
        "课代表在讲台上领读，我在下面跟着念，眼睛还盯着门口。",
        "早读一半在背单词，一半在抄昨天没写完的作业。",
    ),
    "class": (
        "板书抄了两页，老师讲的那道例题我跟上了。",
        "这一节讲新内容，我在课本边上画了几条线。",
        "老师从后门进来绕了一圈，我把桌肚里的卷子往里推了推。",
        "课上到一半有人举手问问题，剩下的时间都在讲那道题。",
    ),
    "evening_study": (
        "晚自习做了半张练习册，最后一道大题放过去了。",
        "教室里只剩翻页声，我把错题本翻了两页又合上。",
        "晚自习把白天的笔记补完了，剩下的时间在背单词。",
    ),
    "break": (
        "课间十分钟，去接水的路上被人在走廊上挤了一下。",
        "一下课就趴在桌上，铃响才起来。",
        "课间在走廊上站了会儿，看操场上的人跑圈。",
    ),
    "sports": (
        "跑操跟着队伍跑完两圈，鞋带松了一次，蹲下系上又追上去。",
        "在队列里站了一整个课间，风从裤腿里灌进来。",
        "跑完去接水，队伍排到楼梯口，铃响前只喝了两口。",
    ),
    "meal": (
        "食堂排队排到楼梯口，最后打了土豆和一份汤。",
        "在食堂吃得很快，汤没喝完就往教室走。",
        "饭吃完还剩十分钟，趴在桌上没睡。",
    ),
    "nap": (
        "午休趴着睡了二十分钟，起来胳膊是麻的。",
        "午休没睡着，一直听旁边翻书。",
    ),
    "dorm": (
        "熄灯前把作业摊在床上写了半页。",
        "宿舍里热水又没了，拿凉水抹了把脸。",
    ),
}

#: 异常句：solo（这一节只有她自己）与 with（在场有人可以入句）。
_ANOMALY_LINES: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "doze": {
        "solo": (
            "眼皮一直往下压，撑着头撑到下课，黑板上的字只剩个影子。",
            "笔从手里滑下去，醒过来的时候已经讲到最后一道题。",
            "困得直点头，掐了自己手背一下才把眼睛睁开。",
        ),
        "with": (
            "困得直点头，{n}用胳膊肘顶了我一下，才没趴下去。",
            "{n}把书立在桌上挡着，我在后面眯了一会儿，铃响才起来。",
        ),
    },
    "lost_focus": {
        "solo": (
            "黑板上的字都认识，连起来不明白，人就飘到窗外去了。",
            "盯着秒针走了一整段，回过神黑板已经擦掉了。",
            "草稿纸上画了一堆没用的圈，一道题都没动。",
        ),
        "with": (
            "{n}喊了我一声才回过神来，老师已经在讲下一页。",
            "跟{n}对了个眼神，两个人都没听懂，谁也没问。",
        ),
    },
    "burst_out": {
        "solo": (
            "憋了半天还是出了声，前面的人回头看了一眼，我低头装作在记笔记。",
            "忍不住咳了一下，声音比想的大，整排都看我。",
        ),
        "with": (
            "{n}不知道嘟囔了句什么，我没忍住笑出了声，被老师看了一眼。",
            "{n}在旁边演了个表情，我趴到桌上才把笑压下去。",
        ),
    },
    "phone": {
        "solo": (
            "手机在兜里震了一下，掏出来按掉，整个手都在桌子底下。",
            "摸出手机看了两眼就塞回去，怕被从后门进来的人看见。",
        ),
        "with": (
            "{n}用书挡着，我在下面看了两眼手机，又塞回兜里。",
            "手机震的时候{n}踢了我一下，我赶紧收起来。",
        ),
    },
    "quiz": {
        "solo": (
            "卷子发下来先翻到最后一道，看完就知道这节不用慌了。",
            "前面填空做了半天，手一直在抖，铃响还剩半页。",
            "随堂测的时候旁边的人比我写得快，笔尖一直没停。",
        ),
        "with": (
            "卷子发下来，{n}先看我一眼，两个人都不敢说话。",
            "{t}站在我旁边看了两分钟，我的笔就停在原地。",
        ),
    },
    "teacher_talk": {
        "solo": (
            "站起来那一下脑子是空的，坐下以后手心全是汗。",
            "被点到名字，说了一句自己都没听清的话，就坐下了。",
        ),
        "with": (
            "{t}点名让我说，{n}在旁边小声给我提示，还是没接上。",
            "老师把我叫住说了两句，{n}在门口等我一起走。",
        ),
    },
    "humor_break": {
        "solo": (
            "后面传过来一句话，前面几个人先笑的，笑声一路铺到讲台。",
            "有人接了个话头，整间教室的气氛就散了，老师敲了两下桌子。",
        ),
        "with": (
            "{n}一开口全班就笑了，{t}敲桌子也没压下来。",
            "{n}在课上抖了个机灵，我笑到趴桌上，笑完什么也没记住。",
        ),
    },
    "equipment_fail": {
        "solo": (
            "投影闪了一下就黑了，等了五六分钟才重新开起来。",
            "电脑卡在开机画面上，老师在讲台上按了半天，课上得断了一截。",
        ),
        "with": (
            "{n}被叫上去弄投影，弄了两分钟没弄好，最后还是换了台机器。",
            "屏幕黑的时候{n}先喊了一声，全班跟着起哄。",
        ),
    },
    "group_work": {
        "solo": (
            "分组的时候没人叫我，我往中间挪了挪，凑进了第三组。",
            "四个人一组，我负责抄，剩下的时间都在听他们讨论。",
        ),
        "with": (
            "跟{n}分在一组，我们俩谁都不想先说，最后是我先开的口。",
            "{n}把活儿分完，我只剩最省事的那一项。",
        ),
    },
    "sports_event": {
        "solo": (
            "跑到第三圈腿就软了，队列里前后都是喘气声。",
            "队列里站了半天，风从裤腿里灌进来，脚一直没暖过来。",
        ),
        "with": (
            "{n}在我后面一直推着我跑，最后半圈谁也没掉队。",
            "跑完扶着栏杆喘，{n}递了半瓶水过来。",
        ),
    },
    "period_cramp": {
        "solo": (
            "腰上一下一下地坠，外套盖在腿上，一节课换了三次坐姿。",
            "疼得没怎么听进去，手一直按在肚子上，撑到下课才去接热水。",
        ),
        "with": (
            "疼得趴在桌上，{n}问了句要不要去医务室，我摇头说不用。",
            "{n}看我不对劲，把热水杯推过来，没多问。",
        ),
    },
    "low_blood_sugar": {
        "solo": (
            "眼前发白了一下，字在抖，才发现早上就喝了袋牛奶。",
            "肚子空得响，握笔的手一直在抖，后半节全在等下课。",
        ),
        "with": (
            "手抖得写不成字，{n}从抽屉里摸出半块饼干塞给我。",
            "饿得坐不住，{n}说下课一起去小卖部，我点了点头。",
        ),
    },
}

#: 场景专属的异常句。
#: **为什么每个桶都要覆盖全**：通用池是按「正课/自习」写的（黑板、讲台、卷子、
#: 「在课上」），一旦跑到课间或食堂就会串味（「课间…在课上抖了个机灵」）。
#: 所以只要这个桶有专属句，就**只用**专属句，不再和通用池混抽。
_SCENE_ANOMALY: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "morning_read": {
        "doze": (
            "早读背到一半人靠在书上眯了一下，被领读声惊醒。",
            "早读嘴巴在动，眼睛闭上了，书页停在同一个单词上。",
        ),
        "lost_focus": (
            "早读嘴巴在动，眼睛盯着窗外的操场。",
            "领读到第三遍我才发现翻错了页，赶紧跟着念。",
        ),
        "low_blood_sugar": (
            "早读还没到一半就饿了，把书包翻了一遍找有没有饼干。",
        ),
        "phone": (
            "早读把手机夹在书里看了两眼，领读的人一转过来就翻页。",
        ),
        "teacher_talk": (
            "早读被叫起来背课文，卡在第二段，站到铃响才坐下。",
        ),
        "group_work": (
            "早读按组分段读，我们组被分到最长的那一段。",
        ),
        "quiz": (
            "早读先默写再背书，默写那半页我写得手发酸。",
        ),
    },
    "evening_study": {
        "doze": (
            "晚自习写着写着就睡着了，笔在纸上划了一道。",
            "晚自习撑着头，眼睛一闭一睁，练习册还停在同一题。",
        ),
        "lost_focus": (
            "晚自习盯着窗外，练习册停在同一页。",
            "晚自习把笔转了半天，草稿纸上一道式子都没写。",
        ),
        "quiz": (
            "晚自习发了张卷子，说是随堂练习，最后还是算分的。",
        ),
        "phone": (
            "晚自习抽屉里亮了一下，我把手机按在腿上。",
            "晚自习把手机压在练习册下面，屏一亮就用手盖住。",
        ),
        "low_blood_sugar": (
            "晚自习还没下课就饿得手抖，翻书包找出一块糖。",
        ),
        "teacher_talk": (
            "晚自习被叫到讲台边站着说了两句，回来接着写。",
        ),
        "group_work": (
            "晚自习按小组对答案，我们这组谁也说不准。",
        ),
    },
    "break": {
        "phone": (
            "课间摸出手机看了两眼，上课铃一响就塞回兜里。",
            "课间靠着走廊的窗台刷了会儿手机，铃响才往回走。",
        ),
        "humor_break": (
            "课间几个人在走廊上笑成一团，铃响才散。",
            "课间被人学了一句老师口头禅，整排都笑，我笑得扶墙。",
        ),
        "sports_event": (
            "课间被人拉下楼打了一会儿球，上课铃响才往回跑。",
        ),
        "lost_focus": (
            "课间站着发了会儿呆，等回过神来走廊已经空了。",
        ),
    },
    "meal": {
        "low_blood_sugar": (
            "排队的时候眼前发白，端着盘子先扒了两口米饭。",
        ),
        "phone": (
            "吃饭的时候把手机立在餐盘边上，一边吃一边看。",
        ),
        "humor_break": (
            "食堂里有人把汤洒了一桌，隔壁几桌都笑起来。",
            "排队时前面那个人跟打菜阿姨讨价还价，后面全在笑。",
        ),
    },
    "nap": {
        "doze": (
            "午休趴着睡了二十分钟，起来胳膊是麻的。",
            "午休睡过了头，被同桌拍醒的时候铃已经响过。",
        ),
        "period_cramp": (
            "午休疼得没睡着，把外套卷起来垫在腰下。",
        ),
        "phone": (
            "午休在被子里看了会儿手机，眼睛酸得睁不开。",
        ),
    },
    "sports": {
        "sports_event": (
            "跑到第三圈腿就软了，队列里全是喘气声。",
            "队列里站了半天，前面的人一停我就撞上去。",
        ),
        "period_cramp": (
            "跑操跑到一半肚子坠得厉害，我跟老师打了个招呼就退到队尾。",
        ),
    },
}

#: 情绪余波的句子。分室内/室外，跑操散场不能写「走出教室」。
_ECHO_LINES: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "up": {
        "in": (
            "这一节上完心里是松的，走出教室的时候还哼了半句。",
            "说不清为什么，这一节听着挺舒服，下课都没急着出去。",
        ),
        "out": ("跑完人是轻的，回教室的路上还跟人说了两句。",),
    },
    "down": {
        "in": (
            "这一节上完心里闷着，坐在座位上没动，等人走空才起来。",
            "整节都没什么精神，笔停在半页上，铃响了才想起来要收书。",
        ),
        "out": ("跑完一个人走在队伍最后，谁也没说话。",),
    },
    "flat": {
        "in": ("收拾书的时候才发现笔记只记了一页，别的没什么。",),
        "out": ("擦完汗跟着队伍往回走，没记住什么。",),
    },
}


def _scene_bucket(beat: Any, state: Any) -> str:
    """这一节属于哪个兜底桶。

    先让 templates.detect_scene 判（唯一真源），再做两处本模块必须自己处理的修正：
    - 跑操类时段：templates 的前缀表把 break_ 一律归成「课间」，大课间因此会拿到
      走廊接水的句子。这里按时段 id / 科目直接钉到 sports；
    - 班会：科目是「班会」时不是学科正课，归 class 桶（句子不涉及学科内容）。
    """
    cues = getattr(beat, "cues", None)
    cues = cues if isinstance(cues, Mapping) else {}
    subject = getattr(beat, "subject", None) or ""
    sid = str(cues.get("slot_id") or getattr(beat, "slot_id", "") or "")
    name = str(cues.get("slot_name") or "")
    nature = str(cues.get("nature") or "")

    if subject == "体育" or sid in ("break_big", "exercise", "morning_exercise"):
        return "sports"
    if sid in ("morning_study",) or nature == "早读" or "早读" in name:
        return "morning_read"
    if nature in ("晚自习",) or sid in ("study_1", "study_2", "self_study", "evening_read"):
        return "evening_study"
    if nature == "午休" or sid == "nap":
        return "nap"

    probe = _SceneProbe(
        slot=sid,
        kind=str(getattr(beat, "kind", "") or ""),
        subject=subject or None,
        text="",
        actors=tuple(a for a in (getattr(beat, "actors", None) or ()) if isinstance(a, str)),
    )
    try:
        scene = _detect_scene(probe, state)
    except Exception:  # noqa: BLE001 - 场景判定坏了也不许把叙事带崩
        scene = "generic"
    if isinstance(scene, str) and scene.startswith("class"):
        return "class"
    return _SCENE_BUCKET.get(scene if isinstance(scene, str) else "", "class")


def _fallback_lines(beat: Any, state: Any) -> Tuple[str, ...]:
    """挑出这一条可用的模板组。缺字段/未知异常一律退到「这一节的正课句」。"""
    anomaly = getattr(beat, "anomaly", ANOMALY_NONE)
    if not isinstance(anomaly, str) or anomaly not in _ANOMALY_LINES:
        anomaly = ANOMALY_NONE
    bucket = _scene_bucket(beat, state)
    cues = getattr(beat, "cues", None)
    cues = cues if isinstance(cues, Mapping) else {}

    if cues.get("echo"):
        valence = _num(getattr(beat, "valence", 0.0), 0.0)
        key = "up" if valence > 0.12 else ("down" if valence < -0.12 else "flat")
        side = "out" if bucket == "sports" else "in"
        return _ECHO_LINES.get(key, {}).get(side) or _ECHO_LINES["flat"]["in"]

    if anomaly == ANOMALY_NONE:
        return _SCENE_LINES.get(bucket) or _SCENE_LINES["class"]

    # 专属句优先且独占：它已经写对了场景，掺进通用池就会把「在课上」带回食堂
    specific = list(_SCENE_ANOMALY.get(bucket, {}).get(anomaly, ()))
    if specific:
        return tuple(specific)
    general = _ANOMALY_LINES.get(anomaly) or {}
    actors = getattr(beat, "actors", None) or ()
    pool: List[str] = []
    if actors and general.get("with"):
        pool += list(general["with"])
    pool += list(general.get("solo") or ())
    if not pool:
        pool = list(_SCENE_LINES.get(bucket) or _SCENE_LINES["class"])
    return tuple(pool)


def _rng(beat: Any, state: Any):
    """兜底句的选句随机流：世界种子 + 时段 + 异常 + 是否余波。

    确定性来自坐标而不是调用次序 —— 同一天重算、离线追平、WebUI 刷新，
    同一句会得到同一句，不会「刷新一下就变了」。
    """
    seed = 0
    try:
        seed = int(_get(state, "meta", "seed", default=0) or 0)
    except (TypeError, ValueError):
        seed = 0
    cues = getattr(beat, "cues", None)
    echo = bool(cues.get("echo")) if isinstance(cues, Mapping) else False
    # 同一天常有多个自由/自习时段，slot_id 一样；把开始时刻也编进坐标，
    # 不同钟点的走神和打瞌睡才有各自的落点，不会每节都复读同一句。
    start = str(cues.get("slot_start") or "") if isinstance(cues, Mapping) else ""
    day_no = _get(state, "career", "day_no", default=0) or 0
    subject = str(getattr(beat, "subject", "") or "")
    return rng_for(seed, "beat_fallback",
                   str(getattr(beat, "slot_id", "") or ""),
                   start, str(day_no), subject,
                   str(getattr(beat, "anomaly", "") or ""),
                   "echo" if echo else "main")


def _fill(text: str, beat: Any, state: Any) -> str:
    """填占位。填不进去就返回原串——绝不因为缺字段抛异常。"""
    cues = getattr(beat, "cues", None)
    cues = cues if isinstance(cues, Mapping) else {}
    actors = [a for a in (getattr(beat, "actors", None) or ()) if isinstance(a, str) and a]
    present = cues.get("present") or []
    first = actors[0] if actors else ""
    role = ""
    for row in present if isinstance(present, (list, tuple)) else ():
        if isinstance(row, Mapping) and row.get("name") == first:
            role = str(row.get("role") or "")
            break
    values = {
        "s": str(getattr(beat, "subject", None) or ""),
        "n": first or "旁边的人",
        "role": role or "同学",
        "t": str(cues.get("teacher") or "") or "老师",
        "slot": str(cues.get("slot_name") or getattr(beat, "slot_id", "") or "这一节"),
        "nature": str(cues.get("nature") or ""),
    }
    try:
        return str(text).format(**values)
    except (KeyError, IndexError, ValueError):
        return str(text)


def fallback(beat: Any, state: Any = None) -> str:
    """生成失败时的模板句（合同签名）。**永不抛异常**。

    缺什么字段都能出话：没有 cues 就按「正课」写，没有名字就不写人。
    最后的兜底串只在输入彻底坏掉（取属性就抛异常）时才会出现 —— 正常路径上
    上游的 has_content 已经把没有内容的时段拦掉了。
    """
    try:
        lines = _fallback_lines(beat, state)
        if not lines:
            return "这一节上完了，别的想不起来了。"
        r = _rng(beat, state)
        text = _fill(lines[r.randrange(len(lines))], beat, state).strip()
        return text or "这一节上完了，别的想不起来了。"
    except Exception:  # noqa: BLE001 - 表达层不许把异常抛给引擎
        return "这一节上完了，别的想不起来了。"

# ================================================================ 二、prompt
def _num(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return default if out != out else out


def _get(obj: Any, *path: str, default: Any = None) -> Any:
    cur = obj
    for key in path:
        if cur is None:
            return default
        if isinstance(cur, Mapping):
            cur = cur.get(key)
        else:
            cur = getattr(cur, key, None)
    return default if cur is None else cur


def _state_traits(state: Any) -> List[str]:
    """她的性格底色（人格标签 + 最强兴趣）。有就写进 prompt，让模型写的「我」像同一个人。"""
    out: List[str] = []
    tags = _get(state, "self_state", "tags", default=[])
    if isinstance(tags, (list, tuple)):
        out += [str(t) for t in tags if isinstance(t, str) and t][:4]
    interests = _get(state, "self_state", "interests", default={})
    if isinstance(interests, Mapping):
        top = sorted(((str(k), _num(v)) for k, v in interests.items()), key=lambda kv: -kv[1])
        out += [k for k, v in top[:2] if v > 0.3]
    return out


def _tier(value: Any, low_word: str, high_word: str) -> str:
    """把 0..1 的读数翻成词。**不许报数**，所以这里一定输出中文档位。"""
    v = _num(value, 0.5)
    if v >= 0.65:
        return high_word
    if v <= 0.35:
        return "很" + low_word
    return "中"


def build_prompt(beat: Any, state: Any = None) -> str:
    """给 planner 的结构化提示（合同签名）。

    结构刻意固定：事实 -> 在场的人 -> 状态 -> 线索 -> 禁止 -> 风格 -> 输出格式。
    事实与禁止都逐行罗列、写成祈使句：模型改不动结构，也绕不开禁止项。
    """
    cues = getattr(beat, "cues", None)
    cues = cues if isinstance(cues, Mapping) else {}
    subject = getattr(beat, "subject", None) or ""
    anomaly = getattr(beat, "anomaly", ANOMALY_NONE)
    nature = str(cues.get("nature") or "")
    slot_name = str(cues.get("slot_name") or getattr(beat, "slot_id", "") or "")
    intensity = _num(getattr(beat, "intensity", 0.0), 0.0)
    valence = _num(getattr(beat, "valence", 0.0), 0.0)
    direction = "偏负面" if valence < -0.15 else ("偏正面" if valence > 0.15 else "中性")
    level = "轻" if intensity < 0.35 else ("中" if intensity < 0.65 else "重")

    present = [p for p in (cues.get("present") or []) if isinstance(p, Mapping)]
    actors = [a for a in (getattr(beat, "actors", None) or ()) if isinstance(a, str) and a]
    teacher = str(cues.get("teacher") or "")
    duty = [str(d) for d in (cues.get("duty") or []) if isinstance(d, str) and d]
    needs = cues.get("needs") if isinstance(cues.get("needs"), Mapping) else {}
    vitae = cues.get("vitae") if isinstance(cues.get("vitae"), Mapping) else {}

    # 主角是**女高中生**：称谓从 core/models.py 取，不在文案里再写一遍
    # （散着写就会出现「她」和「他」混用，或者同一个人一会儿女生一会儿男生）。
    her = SELF_PRONOUN
    lines: List[str] = [
        "# 你是谁",
        "你是一个中国普通高中的女学生，用第一人称写自己刚上完的这一节。",
        "第三人称提到自己时用「%s」，不要用「他」。" % her,
        "",
        "# 这一节的事实（一个字都不许改）",
        "时段：" + (slot_name or "未知") + ("（" + nature + "）" if nature else ""),
        "科目：" + (subject or "无（不是正课）"),
        "老师：" + (teacher or "无"),
        "在场的人：" + ("、".join(actors) if actors else "没有特别的人（教室里有人，但这节没有谁的戏份）"),
    ]
    if duty:
        lines.append("这一节的值日生：" + "、".join(duty))
    lines += [
        "这一节的判定：有「" + ANOMALY_LABEL.get(anomaly, "说不清") + "」这一类事，"
        "强度" + level + "，情绪方向" + direction + "。",
        "强度与方向是判定结果，不要在正文里报数值。",
    ]
    if present:
        lines.append("可以用的人是：")
        for row in present[:2]:
            note = str(row.get("note") or "")
            lines.append("- " + str(row.get("name") or "同学") + "（" + str(row.get("role") or "同学") +
                         ("，" + note if note else "") + "）")
    lines += ["", "# " + her + "此刻的状态（写感受用，不许报数）"]
    if needs:
        lines.append("身体：睡债" + _tier(needs.get("sleep_debt"), "低", "高") +
                     "，疲劳" + _tier(needs.get("fatigue"), "低", "高") +
                     "，专注" + _tier(needs.get("focus"), "低", "高") +
                     "，压力" + _tier(needs.get("stress"), "低", "高"))
    if vitae:
        lines.append("对这一科：能力" + _tier(vitae.get("ability"), "弱", "强") +
                     "，兴趣" + _tier(vitae.get("interest"), "低", "高"))
    traits = _state_traits(state)
    if traits:
        lines.append(her + "的性格底色：" + "、".join(traits))
    lines += ["", "# 可以往这些方向写（是方向，不是剧情）"]
    lines += ["- " + h for h in ANOMALY_HINTS.get(anomaly, ("写这一节最普通的样子",))]
    lines += [
        "",
        "# 禁止（越界这条就不用了）",
        "- 不许出现上面没提到的人名；不许给同学起名字，也不许写「某某同学」。",
        "- 不许改科目、不许写别的科目的课；不许把这一节写成别的时段（不许出现晚自习、午休、早读这类词，除非上面写了）。",
        "- 不许写分数、名次、排名、多少分、几次、第几名，一个数字都不许出现。",
        "- 不许写日期、星期、几点几分。",
        "- 不许编造新的校规、新的考试、新的地点（出了教室去了哪要符合上面的时段）。",
        "- 不许出现英文、代码、JSON、列表、编号、括号说明。",
        "- 不许解释、不许总结、不许升华，不要写「我明白了」「我暗下决心」这类收尾。",
        "",
        "# 风格",
        "- 一到两句中文，第一人称，口语，短句。",
        "- 具体到动作、物件、声音：笔、卷子、黑板、走廊、热水、外套。",
        "- 不要文学腔：不用比喻堆砌，不用「仿佛」「不禁」「涌上心头」，不用感叹号。",
        "- 不用网络烂梗（破防、绝绝子、yyds 之类），不用 emoji。",
        "- 不超过 " + str(MAX_CHARS) + " 个字。",
        "",
        "# 输出",
        "只输出这一到两句正文，不要前缀、不要引号、不要换行分段、不要任何说明。",
    ]
    return "\n".join(lines)


# ================================================================ 三、事实守卫
def _clean(raw: Any) -> str:
    """清掉模型爱加的引号、前缀、代码块。返回空串表示这次不可用。"""
    if not isinstance(raw, str):
        return ""
    text = raw.replace("\ufeff", "").strip()
    if not text:
        return ""
    text = re.sub(re.escape(_FENCE) + r".*?" + re.escape(_FENCE), " ", text, flags=re.S).strip()
    rows = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not rows or len(rows) > MAX_SENTENCES:
        return ""            # 多段 = 它在解释，不是在说话
    text = "".join(rows)
    changed = True
    while changed:
        changed = False
        for label in _LEAD_LABELS:
            if text.startswith(label):
                text = text[len(label):].strip()
                changed = True
        for left, right in _WRAP_PAIRS:
            if len(text) >= 4 and text.startswith(left) and text.endswith(right):
                text = text[len(left):-len(right)].strip()
                changed = True
    return text.strip()


def _subjects_in(text: str) -> set:
    return {s for s in SUBJECTS_ALL if s in (text or "")}


def _names_known(state: Any, beat: Any) -> Tuple[set, set]:
    """返回 (允许出现的人, 名单里所有真实人名)。两者差别就是「编人名」的判据。"""
    allowed = {a for a in (getattr(beat, "actors", None) or ()) if isinstance(a, str) and a}
    cues = getattr(beat, "cues", None)
    cues = cues if isinstance(cues, Mapping) else {}
    teacher = str(cues.get("teacher") or "")
    if teacher:
        allowed.add(teacher)
    roster = set()
    for row in _get(state, "klass", default=[]) or ():
        name = str(_get(row, "name", default="") or "").strip()
        if name:
            roster.add(name)
    for row in _get(state, "npcs", default=[]) or ():
        name = str(_get(row, "name", default="") or "").strip()
        if name:
            roster.add(name)
    for row in (cues.get("present") or ()):
        if isinstance(row, Mapping):
            name = str(row.get("name") or "").strip()
            if name:
                allowed.add(name)
                roster.add(name)
    return allowed, roster


#: 常见姓氏。人名检测必须**以姓氏开头**才算「像名字」，
#: 否则「直到老师」「那个同学」这类普通词会被当成编造的人名（实测误杀过好句子）。
_SURNAMES = frozenset(
    "王李张刘陈杨赵黄周吴徐孙胡朱高林何郭马罗梁宋郑谢韩唐冯于董萧程曹袁邓许傅沈曾彭吕苏卢"
    "蒋蔡贾丁魏薛叶阎余潘杜戴夏钟汪田任姜范方石姚谭廖邹熊金陆郝孔白崔康毛邱秦江史顾侯邵"
    "孟龙万段雷钱汤尹凌黎易常武乔贺赖龚文"
)

#: 名字 + 同学/哥/姐（「李雷同学」）：抓 2~3 字，且首字必须是姓。
_NAME_TAIL = re.compile(r"([\u4e00-\u9fa5]{2,3})(?:同学|主任|哥|姐)")
#: 单姓 + 老师（「陈老师」）：只抓 1 字姓，避免把「数学老师」里的「学」当姓。
_SURNAME_TEACHER = re.compile(r"([\u4e00-\u9fa5])老师")


def _person_mentions(text: str) -> set:
    """粗略抓出「看起来是人名」的片段。

    两道门都要过：首字是常见姓氏 + 后面跟着人物称谓。这样既抓得住
    「李雷同学」「陈老师」这类凭空造的名字，又不会把「直到老师」「那个同学」
    这种句子结构误判成编造人名（第一版没加姓氏门，实测把好句子拦了一批）。
    """
    blob = text or ""
    # 「语文老师」「历史老师」是学科说法，不是人名：先把学科短语抹掉再扫
    for subject in SUBJECTS_ALL:
        blob = blob.replace(subject + "老师", "")
    out = set()
    for match in _NAME_TAIL.finditer(blob):
        token = match.group(1)
        if token[0] in _SURNAMES:
            out.add(token)
    for match in _SURNAME_TEACHER.finditer(blob):
        token = match.group(1)
        if token in _SURNAMES:
            out.add(token)
    return out


def _slot_words_in(text: str) -> set:
    return {w for w in _SLOT_WORDS if w in (text or "")}


def _allowed_digits(beat: Any) -> set:
    """允许正文里出现的阿拉伯数字：cues.facts 里明确授权的那些。

    默认是空集 —— 叙事层不授权任何数字，因为「分数」是判定层根本没算的东西，
    模型写出来必然是编的。
    """
    cues = getattr(beat, "cues", None)
    cues = cues if isinstance(cues, Mapping) else {}
    facts = cues.get("facts")
    out: set = set()
    for item in facts if isinstance(facts, (list, tuple)) else ():
        out |= set(_NUM_RE.findall(str(item)))
    return out


def _accept(text: str, beat: Any, state: Any, allowed_digits: set) -> Tuple[bool, str]:
    """这条正文能不能用。返回 (通过, 原因)。原因只进日志，不给用户看。"""
    if not text:
        return False, "empty"
    if len(text) < MIN_CHARS or len(text) > MAX_CHARS:
        return False, "length"
    for mark in PROMPT_BAN:
        if mark in text:
            return False, "ban:" + mark
    if "{" in text or "}" in text or "\n" in text:
        return False, "format"
    if _LATIN_RE.search(text):
        return False, "latin"
    if any(ch in text for ch in _MARKUP_CHARS):
        return False, "markup"

    sentences = [s for s in _SENT_SPLIT_RE.findall(text) if s.strip()]
    if len(sentences) > MAX_SENTENCES:
        return False, "too_many_sentences"

    # 1) 科目：只能出现这一节自己的科目（没有科目就一个都不许出现）
    subject = getattr(beat, "subject", None)
    ok_subjects = {subject} if isinstance(subject, str) and subject else set()
    if _subjects_in(text) - ok_subjects:
        return False, "subject"

    # 2) 数字：一个都不许新增（allowed_digits 只放行 cues.facts 授权的）
    if set(_NUM_RE.findall(text)) - allowed_digits:
        return False, "number"

    # 3) 人名：不许编、也不许把名单里的人拉进别人的戏
    allowed, roster = _names_known(state, beat)
    # 允许集合里放进老师的姓（「王老师」被写成「王」时不该算编造）
    allowed_with_surname = set(allowed)
    for name in allowed:
        if isinstance(name, str) and name.endswith("老师") and len(name) >= 3:
            allowed_with_surname.add(name[0])
    if _person_mentions(text) - allowed_with_surname - set(GENERIC_ROLES):
        return False, "invented_name"
    # 名单里有、但这一节没在场的人：出现了就是把别人的戏抢过来（也顺便拦「换个名字冒充」）
    if any(name in text for name in (roster - allowed)):
        return False, "wrong_person"

    # 4) 时段：不许把这一节挪到别的时段去
    cues = getattr(beat, "cues", None)
    cues = cues if isinstance(cues, Mapping) else {}
    own_nature = str(cues.get("nature") or "")
    own_slot = str(cues.get("slot_name") or "")
    for word in _slot_words_in(text):
        if word in own_nature or word in own_slot:
            continue
        return False, "slot_shift"

    # 5) 不许把「判定」当台词说出来
    if "强度" in text or "方向" in text or "needs" in text or "cue" in text:
        return False, "meta_leak"
    return True, "ok"


# ================================================================ 四、调用
async def _call_generate(generate: Callable[..., Any], prompt: str, timeout: float) -> str:
    """调模型。宿主注入的是 async def generate(prompt, task_name)；

    同步实现、只收一个参数的实现也接受——接错线不该让整批叙事失败。
    超时用 asyncio.wait_for，超了就抛，由上层回退模板。
    """
    kwargs: Dict[str, Any] = {}
    try:
        sig = inspect.signature(generate)
        positional = [p for p in sig.parameters.values()
                      if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        if len(positional) >= 2:
            kwargs["task_name"] = TASK_NAME
    except (TypeError, ValueError):
        pass
    result = generate(prompt, **kwargs)
    if inspect.isawaitable(result):
        return await asyncio.wait_for(result, max(0.01, float(timeout)))
    return result


async def narrate(shells: Sequence[Any], state: Any, generate: Any = None, *,
                  limit: int = 6,
                  enabled: bool = True,
                  timeout: float = 8.0,
                  max_chars: int = MAX_CHARS) -> List[str]:
    """把一批 Beat 壳写成正文。**永不抛异常**，返回与输入等长的字符串列表。

    参数
    ----
    shells  : core.beats.Beat 列表（或任何同字段对象）。顺序即输出顺序。
    state   : WorldState（也接受 dict），用来取人物名单与世界种子。
    generate: 宿主注入的 async def generate(prompt: str, task_name: str) -> str。
    limit   : 这一批最多让模型写几条，多出来的直接走 fallback（频率控制）。
    enabled : 丰富模式开关；False 时一次都不调模型。
    timeout : 单条超时秒数。
    max_chars: 单条正文上限（守卫用；fallback 不受影响）。

    设计取舍：**只有 needs_llm=True 的壳才值得花钱**。判定层已经把
    「平淡/有事」分好了，叙事层不再二次判断，否则两次判断会互相打架。
    """
    out: List[str] = []
    try:
        items = list(shells or ())
    except TypeError:
        return out

    calls = 0
    for beat in items:
        text = ""
        try:
            wants_llm = bool(getattr(beat, "needs_llm", False))
            usable = (enabled and wants_llm and callable(generate)
                      and calls < max(0, int(limit)))
            if usable:
                calls += 1
                prompt = build_prompt(beat, state)
                try:
                    raw = await _call_generate(generate, prompt, timeout)
                except Exception:  # noqa: BLE001 - 超时/报错/取消一律回退
                    raw = ""
                cleaned = _clean(raw)
                ok, _why = _accept(cleaned, beat, state, _allowed_digits(beat))
                if ok and len(cleaned) <= max(0, int(max_chars)):
                    text = cleaned
        except Exception:  # noqa: BLE001 - 单条失败不牵连整批
            text = ""
        if not text:
            text = fallback(beat, state)
        out.append(text)

    while len(out) < len(items):
        out.append(fallback(items[len(out)], state))
    return out


def count_calls(shells: Sequence[Any], *, limit: int = 6, enabled: bool = True) -> int:
    """这一批会被敲几次模型（不真调）。给宿主做预算与日志用。"""
    if not enabled:
        return 0
    try:
        wants = sum(1 for b in shells or () if bool(getattr(b, "needs_llm", False)))
    except TypeError:
        return 0
    return max(0, min(wants, int(limit)))