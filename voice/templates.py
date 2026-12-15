# -*- coding: utf-8 -*-
"""表达层 · 模板池 + 细节池。

职责只有一个：把引擎产出的 LifeEvent 拼成**一句像高中生说的话**。不调 LLM、不读文件、
不碰宿主 SDK，可以脱离 MaiBot 单测。

三条硬约束（旧原型踩过的坑，别踩第二次）：

1. **分维度对齐**：模板要哪个槽，就只从「同维度」的细节池抽。语文课的模板永远拿不到
   数学老师「突击小测」这种细节 —— 池子按 场景 / 科目 / 档位 切好，每个场景允许用哪些池
   写在 SCENE_POOLS 里（白名单，不是黑名单），validate_templates() 会逐条核对。
   想加新模板时先看白名单，越界会被校验抓出来。
2. **近用避让**：同一条模板、同一个细节，最近 N 次不再用；池子抽干了才放宽。
   随机源一律用注入的 rng（默认按 state.meta.seed + 事件坐标派生），
   **不用全局 random** —— 否则离线追平与回放会对不上。
3. **永不抛异常**：缺字段、脏数据、state 是 dict 还是 dataclass 都要出活；
   最差退化成一两句最短的兜底话。render() 是全模块唯一的正式入口。

对外：render(ev, state) -> str，以及若干校验 / 工具函数。
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping, Sequence

try:  # 插件里按宿主的方式导入（plugin 目录在 sys.path 上）
    from core.models import LifeEvent  # noqa: F401 - 供调用方与本模块类型标注使用
    from core.rng import rng_for, weighted
except ImportError:  # 作为包被间接导入时退回相对导入
    from ..core.models import LifeEvent  # type: ignore[no-redef]  # noqa: F401
    from ..core.rng import rng_for, weighted  # type: ignore[no-redef]

__all__ = [
    "render", "detect_scene", "validate_templates", "reset_history",
    "History", "Template", "SCENES", "TEMPLATES", "SCENE_POOLS", "POOLS", "CLOSERS",
]


# ================================================================ 一、细节池
# 池子里的每一条都是一个「从句」，不带句号，由模板负责接。
# 硬性文风：口语、具体到动作和物件、不写书面语、不用网络烂梗、不每句都感叹。

MORNING = (
    "背到第四单元的单词，前面几个单元又忘了",
    "英语书翻在同一页，人已经飘走了",
    "抄单词抄了两行就手酸，字越写越飘",
    "数学作业还空着最后两道大题",
    "暖气片是凉的，手插在袖子里写字",
    "窗玻璃上一层雾，用手指划了个圈又擦掉",
    "值日没擦黑板，被写上了「今天早读」",
    "课文读得挺响，眼睛一直盯着门口看谁来",
    "同桌一直没来，椅子上的书摊了一整天",
    "前一天没背完的古文，硬着头皮往下念",
)

WEAK = (
    "笔记记到一半就开始画框框",
    "老师说什么我都点头，一个没听进去",
    "课本立在前面挡着，人往下缩",
    "一道题看了三遍还没看懂",
    "把笔盖咬得全是牙印",
    "草稿纸上写满了没用的式子",
    "黑板上每个字都认识，连起来不明白",
    "困得直点头，掐了自己手背一下",
    "最后十分钟就盯着秒针走",
)

STRONG = (
    "老师出的题我第一个算出来",
    "被叫上去写板书，没怎么卡",
    "顺手把同桌那道题讲明白了",
    "这节课的例题我预习过，跟得特别顺",
    "老师讲到一半，我先说出了答案",
    "举手被点到，答完了还有点得意",
    "下课铃响了，心里有点不想走",
)

FLAT = (
    "上到一半开始算还有几分钟下课",
    "把课本翻到后面一课先看了看",
    "老师在念课件，我在抄黑板角上的日期",
    "听是听了，没什么感觉",
    "脑子里一直在想中午吃什么",
    "抄完笔记才发现抄漏了一行",
    "窗外的树叶一直在响，比课本有意思",
)

BIG_BREAK = (
    "跑操到第三圈开始偷着走",
    "口号喊得比谁都响，其实是喊给后面盯着的班主任听",
    "广播体操第三节永远做反",
    "鞋带松了，跑到一半蹲下去系",
    "太阳正好照在眼睛上，眯着跑完",
    "集合站队排到最后一个",
    "小卖部人太多，只买到一瓶水",
    "隔壁班队形比我们齐，班主任脸色不太好看",
    "做完操还剩一会儿，都靠在墙边站着",
)

BREAK = (
    "去接水，饮水机前排了四五个人，上课铃响了才轮到我",
    "趴在桌上闭了一会儿眼，被上课铃吓一跳",
    "去厕所顺路看了一眼楼下的球场",
    "抄前桌的作业，抄错了一道",
    "被叫去办公室搬作业本",
    "擦黑板擦到一半，粉笔灰呛得直咳",
    "前桌在讲昨天看的剧，我插了两句",
    "只够把水喝完，别的什么也没干",
    "把下节课的书先摆出来，然后就没别的事干了",
)

LUNCH_GOOD = (
    "抢到最后一份红烧肉",
    "窗口的阿姨今天手没抖，多给了半勺",
    "米饭刚出锅，冒着热气",
    "和同学拼了一碗汤，喝完还想再来一碗",
    "今天有鸡腿，坐下来第一件事是先拍照",
    "打饭的队伍正好断在我前面",
)

LUNCH_OK = (
    "两个菜一份饭，米饭有点硬",
    "番茄炒蛋里只有番茄",
    "排到我的时候前面那道菜刚好没了，换了个差不多的",
    "三个人挤一张桌子，菜放中间分着吃",
    "汤是免费的，喝了两碗，菜就吃得少了",
    "不锈钢餐盘边上蹭了一圈油，拿纸擦了两下",
)

LUNCH_BAD = (
    "只打了两个素菜，饭剩了半盒",
    "菜里全是萝卜，肉片薄得能透光",
    "刷卡之后看了一眼余额，后面几天得省着",
    "排到窗口只剩最后一点菜底",
    "吃两口就放下了，回教室泡了包面",
    "阿姨手一抖，一勺菜里有半勺是汤",
)

NOON = (
    "趴在桌上，胳膊压得发麻也没睡着",
    "教室后面有人翻书，声音一直没停",
    "窗帘没拉严，一道光正好落在眼睛上",
    "班主任从后门进来巡了一圈",
    "拿外套蒙着头，其实在偷偷看小说",
    "睡到一半被预备铃叫醒，起来更困",
    "同桌趴着打呼，我拿笔敲了敲桌角",
    "走廊里有篮球在地下拍，一直拍到铃响",
)

PE = (
    "整队整了十分钟，跑两圈就解散",
    "篮球场上挤了十来个，一个球投不进去",
    "自由活动，坐在操场边看别人打",
    "体育老师吹了半天哨没人听",
    "太阳晒得人发昏，跑完一口水都没了",
    "被撞了一下，膝盖擦破点皮",
    "有人把球踢到围墙外面，翻出去捡",
    "测了一千米，跑完扶着膝盖站不住",
)

EVENING = (
    "整间教室只剩笔尖划纸的声音",
    "灯管闪了两下才稳住",
    "窗外的球场还亮着灯，人已经走光了",
    "卷子翻到第三页就卡住了",
    "困得直点头，站起来到教室后面站着写",
    "值班老师从后门进来，我赶紧把手机塞进抽屉",
    "旁边的人已经把明天的作业写完了",
    "抄了后面的答案，抄完心里也不舒服",
    "两张卷子刷完，手都是酸麻的",
)

DORM = (
    "查房的电筒从门缝扫过一遍，全宿舍瞬间安静",
    "熄灯了还在聊，谁说话大声谁被点名",
    "有人把被子堆成人形，假装我在睡",
    "热水早没了，用凉水冲了个澡",
    "躺下才发现作业还有一页没写",
    "手机亮度调到最低，藏在被子里",
    "聊到班主任以前带过哪一届，越聊越起劲",
    "上铺翻身，床板吱呀一声",
)

NIGHT = (
    "反正也睡不着，就接着往下划",
    "外面偶尔有车过去，灯从窗帘缝扫进来",
    "定了六点的闹钟，自己也知道起不来",
    "明天早读要默写，一句都没背",
    "被子里闷得慌，把头伸出来喘口气",
    "手机剩百分之三的电，充电线在床底下",
    "楼道里还有人走动，脚步一响就停一下",
)

WEEKEND = (
    "睡到十点，起来我妈已经把菜买回来了",
    "作业一点没动，先把手机刷了一遍",
    "把房间收拾了一下，其实就是把东西挪了个地方",
    "骑车出去转了一圈，回来路上买了杯奶茶",
    "下午睡了两个小时，起来天已经黑了",
    "看了一下午课外书，作业还在桌上摊着",
    "被我妈叫去超市拎东西",
    "跟同学在球场打了两小时，回来腿都是软的",
    "补课补到四点半，出来天已经擦黑",
)

EXAM_BEFORE = (
    "历史还有三章没背，决定先睡",
    "把错题本翻了一遍，越翻越没底",
    "把公式抄在便利贴上，贴在桌角",
    "考场座位号贴出来，我在最后一排靠窗",
    "复习到十一点半，脑子已经转不动",
    "把课本翻了一遍，看哪儿都觉得没看过",
)

EXAM_AFTER = (
    "成绩贴在后门边上，一堆人挤着看",
    "答题卡上最后一道大题只写了个解",
    "名次出来，从后面往前找很快就找到了",
    "想对答案，又怕知道自己错在哪",
    "班主任把卷子摔在讲台上",
    "比上次多考了二十来分，走路都觉得轻",
    "回家路上一直在想那道选择到底选哪个",
)

TALK = (
    "班主任把眼镜摘下来擦了一下，我就知道要开始了",
    "办公室的椅子比教室的矮一截，坐着不舒服",
    "先问最近是不是有什么事，再绕回成绩",
    "让我把手机放桌上，写了半页检讨",
    "最后说不是不让你玩，是时候不对",
    "出来的时候走廊里已经没人，晚自习开始了",
    "给我妈打了个电话，我站在办公室门口听",
    "说着说着我自己也觉得没理",
)

MATE = (
    "借了我一支笔，说下课还，到现在没还",
    "把笔记推过来一半，让我抄完再还",
    "下课拉着我去小卖部，非要请我",
    "传纸条问我第四节换不换座位",
    "说我上次那道题讲得比老师清楚",
    "打闹的时候把我书碰掉了，捡起来道了歉",
    "说周末一起去打球，我说看情况",
)

#: 放学后 / 周末在家能发生的人际细节。
#: 学校那套（下课、小卖部、传纸条、换座位）在家里一律说不通，
#: 「课间聊了两句」就是这么冒出来的——按场合分池，不让两套词混用。
MATE_HOME = (
    "在微信上问我要作业拍到第几页",
    "打电话过来，两个人沉默了半分钟谁也没挂",
    "在群里发了个表情包，被回了一串更离谱的",
    "说家里刚吵完架，我也没接话",
    "约我明天出去，我说看我妈让不让",
    "发来一段语音，背景里全是她家电视的声音",
    "聊到作业还没写完，两个人一起叹气",
)

TEACHER_TALK = (
    "在走廊上叫住我，问上次那道题弄明白没有",
    "顺口提了一句我这次考得还行",
    "让我把作业本收齐送过去",
    "上课点我回答，没答上来也没说什么",
    "在班上说了一句「有人最近心思不在学习上」，没点名",
    "把上次的卷子单独抽出来递给我",
)

FAMILY = (
    "打电话来问月考排多少名",
    "说天冷了让多穿一件，那件在柜子最上面",
    "问钱够不够，我说够",
    "发了一张家里做的菜的照片",
    "说到一半被打断，说别耽误我学习",
    "让我周末回去一趟，说有事商量",
    "说隔壁谁谁又考了多少，我嗯了两声",
)

GENERIC = (
    "就这么过去了",
    "没什么特别的，一天过了一半",
    "该做的做完了，剩下的往后拖",
    "一整天都在赶下一件事",
    "时间过得比想得快",
)

# 教师习惯按科目切（原型里「数学课被放电影了」就是这里串味的）——
# 池子是函数，拿到 ctx 才知道是哪个科目，模板只能从同科目的习惯里抽。
HABITS = {
    "数学": ("拖堂拖到下课铃响完", "突击小测", "点名上去算题",
             "一道题讲三种解法", "讲到最后一题正好下课"),
    "语文": ("让人站起来朗读", "布置随笔", "念范文念了半节课",
             "分析一句话分析了十分钟"),
    "英语": ("放听力放到一半卡了", "让全班跟读三遍", "抽查背课文",
             "讲语法讲到预备铃响"),
    "物理": ("占课间讲最后一道大题", "演示实验没成功", "画受力分析画满整块黑板",
             "留了五道大题"),
    "化学": ("演示实验炸了一下", "让大家闻试剂", "抄方程式抄到黑板没地方",
             "讲有机讲到下课"),
    "生物": ("拿挂图讲细胞", "放视频放到没声音", "讲遗传讲得特别快"),
    "政治": ("念课本念了一节课", "让我们背大段材料", "讲时政讲到跑题"),
    "历史": ("讲故事讲到重点没讲", "让人上来画时间轴", "把年份念了一遍"),
    "地理": ("讲洋流讲到下课", "画地图画了半节课", "拿着地球仪转了半天"),
    "体育": ("整队整了十分钟", "自由活动", "跑圈跑了四圈"),
    "音乐": ("放视频", "让大家唱一遍", "讲乐理讲到下课"),
    "美术": ("让画画交作业", "放幻灯片", "讲色彩讲了一节课"),
    "信息": ("自由上机", "讲算法讲得很快", "机房有几台机器开不了机"),
}

GENERIC_HABITS = ("讲评作业讲到下课", "念课件念了一节课", "讲着讲着讲到自己以前的学生")

# 语气收尾：只有对应标签 / 状态命中才挂，且不是每句都挂（默认 40% 概率）。
CLOSERS = {
    "夜猫子": ("反正睡了也睡不着。", "这个点我反倒清醒。", "夜里脑子转得比白天快。"),
    "摆烂中": ("算了，先这样。", "不想管了。", "反正也补不回来。"),
    "粘人": ("想找个人说两句。", "一个人闷得慌。", "有点想找人聊会儿。"),
    "数学恐惧": ("看见这几个字就头疼。", "数学我是真的没法子。"),
    "tired": ("眼睛睁不太开。", "脑子像塞了棉花。", "眼皮一直往下掉。"),
    "stress": ("心里一直压着件事。", "总觉得有什么没做完。"),
}


# ================================================================ 二、场景
# 场景是「模板池的名字空间」，也是细节池白名单的键。

SCENES = (
    "morning_read", "class_weak", "class_strong", "class_flat",
    "big_break", "break", "lunch_good", "lunch_ok", "lunch_bad",
    "noon_rest", "pe", "evening_study", "dorm_talk", "late_night",
    "weekend", "exam_before", "exam_after", "talked",
    "social_classmate", "social_classmate_home", "social_teacher", "social_family",
    "generic",
)

# 场景 -> 允许使用的细节池（白名单）。跨维度就是串味，校验会拦。
SCENE_POOLS = {
    "morning_read": frozenset({"morning"}),
    "class_weak": frozenset({"subject_class", "teacher_name", "habit", "weak"}),
    "class_strong": frozenset({"subject_class", "teacher_name", "habit", "strong"}),
    "class_flat": frozenset({"subject_class", "teacher_name", "habit", "flat"}),
    "big_break": frozenset({"big_break"}),
    "break": frozenset({"brk"}),
    "lunch_good": frozenset({"lunch_good"}),
    "lunch_ok": frozenset({"lunch_ok"}),
    "lunch_bad": frozenset({"lunch_bad"}),
    "noon_rest": frozenset({"noon"}),
    "pe": frozenset({"pe"}),
    "evening_study": frozenset({"evening"}),
    "dorm_talk": frozenset({"dorm"}),
    "late_night": frozenset({"night"}),
    "weekend": frozenset({"weekend"}),
    "exam_before": frozenset({"exam_before"}),
    "exam_after": frozenset({"exam_after"}),
    "talked": frozenset({"talk"}),
    "social_classmate": frozenset({"who", "mate"}),
    "social_classmate_home": frozenset({"who", "mate_home"}),
    "social_teacher": frozenset({"who", "teacher_talk"}),
    "social_family": frozenset({"who", "family"}),
    "generic": frozenset({"generic"}),
}

# meta["scene"] 里可能出现的别名（中文场景名 / 内部名 / 英文名）。
SCENE_ALIASES = {
    "morning_read": "morning_read", "早自习": "morning_read", "早读": "morning_read",
    "class": "class", "课堂": "class", "上课中": "class", "上课": "class",
    "class_weak": "class_weak", "class_strong": "class_strong", "class_flat": "class_flat",
    "big_break": "big_break", "大课间": "big_break", "出操": "big_break", "跑操": "big_break",
    "break": "break", "课间": "break",
    "lunch": "lunch", "午餐": "lunch", "午饭": "lunch", "晚餐": "lunch", "晚饭": "lunch",
    "lunch_good": "lunch_good", "lunch_ok": "lunch_ok", "lunch_bad": "lunch_bad",
    "noon_rest": "noon_rest", "午休": "noon_rest",
    "pe": "pe", "体育": "pe", "体育课": "pe",
    "evening_study": "evening_study", "晚自习": "evening_study", "晚读": "evening_study",
    "自习": "evening_study", "课后自习": "evening_study",
    "dorm_talk": "dorm_talk", "宿舍": "dorm_talk", "卧谈": "dorm_talk", "宿舍卧谈": "dorm_talk",
    "late_night": "late_night", "深夜": "late_night", "睡前": "late_night", "熬夜": "late_night",
    "weekend": "weekend", "周末": "weekend",
    "exam": "exam", "考试": "exam", "周测": "exam", "月考": "exam",
    "exam_before": "exam_before", "考前": "exam_before",
    "exam_after": "exam_after", "考后": "exam_after",
    "talked": "talked", "约谈": "talked", "被约谈": "talked", "办公室": "talked",
    "social": "social", "人际": "social",
    "study": "evening_study", "meal": "lunch", "rest": "noon_rest",
    "wake": "morning_read", "free": "generic", "life": "generic",
    "social_classmate": "social_classmate", "social_teacher": "social_teacher",
    "social_family": "social_family",
    "generic": "generic", "生活": "generic",
}

# slot id 精确匹配（避免 "period" 里命中 "pe" 这类子串误判）。
# 键一半来自 core.clock 的真实 id，一半留给外部调用方自己起的名字。
_SLOT_EXACT = {
    "morning_read": "morning_read", "morning": "morning_read",
    "morning_study": "morning_read", "wake": "morning_read",
    "big_break": "big_break", "break_big": "big_break",
    "exercise": "big_break", "activity": "big_break",
    "break": "break", "recess": "break", "prep": "break",
    "lunch": "lunch", "dinner": "lunch", "meal": "lunch",
    "noon_rest": "noon_rest", "nap": "noon_rest",
    "pe": "pe", "sport": "pe", "sports": "pe",
    "evening_study": "evening_study", "study": "evening_study",
    "self_study": "evening_study", "evening_read": "evening_study",
    "dorm_talk": "dorm_talk", "dorm": "dorm_talk", "wash": "dorm_talk",
    "late_night": "late_night", "sleep": "late_night", "night": "late_night",
    "sleep_late": "late_night", "before_sleep": "late_night",
    "weekend": "weekend",
    "exam": "exam", "exam_before": "exam_before", "exam_after": "exam_after",
    "talked": "talked", "talk": "talked",
    "class": "class", "free": "generic",
    "commute": "generic", "evening_free": "generic",
}

# 带序号的 id 走前缀匹配（period_1 / break_3 / study_2）
_SLOT_PREFIX = (
    ("period_", "class"),
    ("break_", "break"),
    ("study_", "evening_study"),
)

# slot 字符串 -> 场景族。顺序有意义：「大课间」必须排在「课间」之前。
_SLOT_RULES = (
    # 早自习必须排在「自习」之前，否则 morning_study 会被 study 兜到底下的晚自习场景
    (("早自习", "早读", "morning_read", "morning_study", "morning"), "morning_read"),
    (("大课间", "出操", "跑操", "big_break"), "big_break"),
    (("课间", "break", "recess"), "break"),
    (("午餐", "午饭", "lunch"), "lunch"),
    (("晚餐", "晚饭", "dinner"), "lunch"),
    (("午休", "noon_rest", "nap"), "noon_rest"),
    (("体育", "pe_", "sport"), "pe"),
    (("晚自习", "晚读", "自习", "evening_study", "evening_study_"), "evening_study"),
    # 只剩裸 study 时才当自习；傍晚自习与早自习已分别由上面两条吃掉
    (("study",), "evening_study"),
    (("卧谈", "宿舍", "dorm"), "dorm_talk"),
    (("深夜", "睡前", "night", "sleep"), "late_night"),
    (("周末", "weekend", "saturday", "sunday"), "weekend"),
    (("考试", "月考", "周测", "exam"), "exam"),
    (("约谈", "办公室", "talk"), "talked"),
    (("上课", "课堂", "class", "period", "第一节", "第二节", "第三节",
      "第四节", "第五节", "第六节", "第七节"), "class"),
)


# ================================================================ 三、模板
@dataclass(frozen=True)
class Template:
    """一条模板。

    slots 是 (占位名, 池名) 的有序对：**占位名与池名一起声明**，
    所以「模板要哪个槽、从哪个维度抽」是写死在数据里的，不靠运行期猜。
    """
    id: str
    scene: str
    text: str
    slots: tuple[tuple[str, str], ...] = ()
    weight: float = 1.0
    # 硬门：需要有其中任意一个标签才可能被选中（措辞专用模板）
    need_tags: tuple[str, ...] = ()
    # 软加权：标签命中就更容易被选中
    boost_tags: tuple[str, ...] = ()
    # 硬门：只对某些科目开放（空 = 全部）
    subjects: tuple[str, ...] = ()


def _t(tid: str, scene: str, text: str, slots: Sequence[tuple[str, str]], *,
       weight: float = 1.0, need_tags: Sequence[str] = (),
       boost_tags: Sequence[str] = (), subjects: Sequence[str] = ()) -> Template:
    return Template(id=tid, scene=scene, text=text, slots=tuple(slots), weight=weight,
                    need_tags=tuple(need_tags), boost_tags=tuple(boost_tags),
                    subjects=tuple(subjects))


TEMPLATES = (
    # ---- 早自习
    _t("morning.1", "morning_read", "早自习，{morning}。", (("morning", "morning"),)),
    _t("morning.2", "morning_read", "{morning}，课本还立在桌上。", (("morning", "morning"),)),
    _t("morning.3", "morning_read", "早读念了二十分钟，{morning}。", (("morning", "morning"),)),
    _t("morning.4", "morning_read", "教室还没热起来，{morning}。", (("morning", "morning"),)),
    _t("morning.5", "morning_read", "盯着书，{morning}。", (("morning", "morning"),)),
    _t("morning.6", "morning_read", "早自习快结束才回过神，{morning}。",
       (("morning", "morning"),)),
    _t("morning.7", "morning_read", "闹钟响第三遍才爬起来，{morning}。",
       (("morning", "morning"),), boost_tags=("夜猫子",)),

    # ---- 上课中（弱 / 强 / 中性，按科目情绪）
    _t("class_weak.1", "class_weak", "{subject_class}被老师{habit}，{weak}。",
       (("subject_class", "subject_class"), ("habit", "habit"), ("weak", "weak"))),
    _t("class_weak.2", "class_weak", "{subject_class}，老师{habit}，{weak}。",
       (("subject_class", "subject_class"), ("habit", "habit"), ("weak", "weak"))),
    _t("class_weak.3", "class_weak", "在{subject_class}上，{weak}。",
       (("subject_class", "subject_class"), ("weak", "weak"))),
    _t("class_weak.4", "class_weak", "整节{subject_class}都在等下课，{weak}。",
       (("subject_class", "subject_class"), ("weak", "weak"))),
    _t("class_weak.5", "class_weak", "{teacher}在讲台上{habit}，{weak}。",
       (("teacher", "teacher_name"), ("habit", "habit"), ("weak", "weak"))),
    _t("class_weak.6", "class_weak", "{subject_class}上{weak}，老师{habit}也没人吭声。",
       (("subject_class", "subject_class"), ("habit", "habit"), ("weak", "weak"))),
    _t("class_weak.7", "class_weak", "{subject_class}，{weak}，这节我基本上放弃了。",
       (("subject_class", "subject_class"), ("weak", "weak")), boost_tags=("摆烂中",)),
    _t("class_weak.8", "class_weak", "{subject_class}又是{teacher}的，{weak}。",
       (("subject_class", "subject_class"), ("teacher", "teacher_name"), ("weak", "weak")),
       subjects=("数学",), boost_tags=("数学恐惧",)),

    _t("class_strong.1", "class_strong", "{subject_class}还行，{strong}。",
       (("subject_class", "subject_class"), ("strong", "strong"))),
    _t("class_strong.2", "class_strong", "{subject_class}上，{strong}。",
       (("subject_class", "subject_class"), ("strong", "strong"))),
    _t("class_strong.3", "class_strong", "{subject_class}，老师{habit}，不过{strong}。",
       (("subject_class", "subject_class"), ("habit", "habit"), ("strong", "strong"))),
    _t("class_strong.4", "class_strong", "在{subject_class}上，{strong}，这节课过得挺快。",
       (("subject_class", "subject_class"), ("strong", "strong"))),
    _t("class_strong.5", "class_strong", "{teacher}讲的我都跟上了，{strong}。",
       (("teacher", "teacher_name"), ("strong", "strong"))),

    _t("class_flat.1", "class_flat", "{subject_class}，{flat}。",
       (("subject_class", "subject_class"), ("flat", "flat"))),
    _t("class_flat.2", "class_flat", "{subject_class}上老师{habit}，{flat}。",
       (("subject_class", "subject_class"), ("habit", "habit"), ("flat", "flat"))),
    _t("class_flat.3", "class_flat", "在{subject_class}上，{flat}。",
       (("subject_class", "subject_class"), ("flat", "flat"))),
    _t("class_flat.4", "class_flat", "整节{subject_class}没什么事，{flat}。",
       (("subject_class", "subject_class"), ("flat", "flat"))),

    # ---- 大课间
    _t("big_break.1", "big_break", "大课间，{big_break}。", (("big_break", "big_break"),)),
    _t("big_break.2", "big_break", "出操，{big_break}。", (("big_break", "big_break"),)),
    _t("big_break.3", "big_break", "{big_break}，回教室的时候铃已经响了。",
       (("big_break", "big_break"),)),
    _t("big_break.4", "big_break", "大课间二十分钟，{big_break}。",
       (("big_break", "big_break"),)),

    # ---- 课间
    _t("break.1", "break", "课间{brk}。", (("brk", "brk"),)),
    _t("break.2", "break", "{brk}。", (("brk", "brk"),)),
    _t("break.3", "break", "十分钟，{brk}。", (("brk", "brk"),)),
    _t("break.4", "break", "下了课，{brk}。", (("brk", "brk"),)),

    # ---- 午餐三档
    _t("lunch_good.1", "lunch_good", "午饭{lunch_good}，这顿吃得挺满足。",
       (("lunch_good", "lunch_good"),)),
    _t("lunch_good.2", "lunch_good", "{lunch_good}，中午算是过好了。",
       (("lunch_good", "lunch_good"),)),
    _t("lunch_good.3", "lunch_good", "在饭堂{lunch_good}，回来路上还在想那口味。",
       (("lunch_good", "lunch_good"),)),
    _t("lunch_ok.1", "lunch_ok", "午饭{lunch_ok}。", (("lunch_ok", "lunch_ok"),)),
    _t("lunch_ok.2", "lunch_ok", "{lunch_ok}，吃饱是吃饱了。", (("lunch_ok", "lunch_ok"),)),
    _t("lunch_ok.3", "lunch_ok", "在饭堂{lunch_ok}，吃完直接回教室。",
       (("lunch_ok", "lunch_ok"),)),
    _t("lunch_bad.1", "lunch_bad", "午饭{lunch_bad}，下午估计得饿。",
       (("lunch_bad", "lunch_bad"),)),
    _t("lunch_bad.2", "lunch_bad", "{lunch_bad}，这顿真是凑合。",
       (("lunch_bad", "lunch_bad"),)),
    _t("lunch_bad.3", "lunch_bad", "在饭堂{lunch_bad}，坐着发了会儿呆。",
       (("lunch_bad", "lunch_bad"),)),

    # ---- 午休
    _t("noon.1", "noon_rest", "午休的时候，{noon}。", (("noon", "noon"),)),
    _t("noon.2", "noon_rest", "趴了一会儿，{noon}。", (("noon", "noon"),)),
    _t("noon.3", "noon_rest", "午休半个小时，{noon}。", (("noon", "noon"),)),

    # ---- 体育课
    _t("pe.1", "pe", "体育课{pe}。", (("pe", "pe"),)),
    _t("pe.2", "pe", "体育课{pe}，回教室一身汗。", (("pe", "pe"),)),
    _t("pe.3", "pe", "这节体育课{pe}。", (("pe", "pe"),)),

    # ---- 晚自习
    _t("evening.1", "evening_study", "晚自习，{evening}。", (("evening", "evening"),)),
    _t("evening.2", "evening_study", "晚自习两节，{evening}。", (("evening", "evening"),)),
    _t("evening.3", "evening_study", "在晚自习上，{evening}。", (("evening", "evening"),)),
    _t("evening.4", "evening_study", "抬头看了一眼表，{evening}。", (("evening", "evening"),)),
    _t("evening.5", "evening_study", "卷子摊在桌上，{evening}。", (("evening", "evening"),),
       boost_tags=("摆烂中",)),

    # ---- 宿舍卧谈
    _t("dorm.1", "dorm_talk", "宿舍{dorm}。", (("dorm", "dorm"),)),
    _t("dorm.2", "dorm_talk", "熄灯以后，{dorm}。", (("dorm", "dorm"),)),
    _t("dorm.3", "dorm_talk", "躺床上，{dorm}。", (("dorm", "dorm"),)),
    _t("dorm.4", "dorm_talk", "{dorm}，聊到十二点才停。", (("dorm", "dorm"),),
       boost_tags=("粘人",)),

    # ---- 深夜
    _t("night.1", "late_night", "快十二点了，{night}。", (("night", "night"),)),
    _t("night.2", "late_night", "熄灯之后，{night}。", (("night", "night"),)),
    _t("night.3", "late_night", "夜里醒着，{night}。", (("night", "night"),),
       boost_tags=("夜猫子",)),
    _t("night.4", "late_night", "这个点还没睡，{night}。", (("night", "night"),),
       boost_tags=("夜猫子",)),
    _t("night.5", "late_night", "{night}，明天还有早读。", (("night", "night"),)),

    # ---- 周末
    _t("weekend.1", "weekend", "周末{weekend}。", (("weekend", "weekend"),)),
    _t("weekend.2", "weekend", "{weekend}，一天就过去了。", (("weekend", "weekend"),)),
    _t("weekend.3", "weekend", "今天基本就是{weekend}。", (("weekend", "weekend"),)),
    _t("weekend.4", "weekend", "在家{weekend}。", (("weekend", "weekend"),)),
    _t("weekend.5", "weekend", "{weekend}，也没人找我。", (("weekend", "weekend"),),
       boost_tags=("粘人",)),

    # ---- 考试前后
    _t("exam_before.1", "exam_before", "考前，{exam_before}。",
       (("exam_before", "exam_before"),)),
    _t("exam_before.2", "exam_before", "明天就考了，{exam_before}。",
       (("exam_before", "exam_before"),)),
    _t("exam_before.3", "exam_before", "复习的时候{exam_before}。",
       (("exam_before", "exam_before"),)),
    _t("exam_after.1", "exam_after", "考完，{exam_after}。", (("exam_after", "exam_after"),)),
    _t("exam_after.2", "exam_after", "成绩出来，{exam_after}。",
       (("exam_after", "exam_after"),)),
    _t("exam_after.3", "exam_after", "发卷子的时候{exam_after}。",
       (("exam_after", "exam_after"),)),

    # ---- 被约谈
    _t("talked.1", "talked", "班主任找我谈话，{talk}。", (("talk", "talk"),)),
    _t("talked.2", "talked", "被叫去办公室，{talk}。", (("talk", "talk"),)),
    _t("talked.3", "talked", "谈话谈了二十分钟，{talk}。", (("talk", "talk"),)),

    # ---- 人际
    _t("mate.1", "social_classmate", "{who}{mate}。",
       (("who", "who"), ("mate", "mate"))),
    _t("mate.2", "social_classmate", "跟{who}聊了两句，{mate}。",
       (("who", "who"), ("mate", "mate"))),
    _t("mate.3", "social_classmate", "{who}那边，{mate}。",
       (("who", "who"), ("mate", "mate"))),
    # 在家（放学后 / 周末）：同一个「谁」，换一套在家成立的细节
    _t("mate_home.1", "social_classmate_home", "{who}{mate_home}。",
       (("who", "who"), ("mate_home", "mate_home"))),
    _t("mate_home.2", "social_classmate_home", "跟{who}聊了两句，{mate_home}。",
       (("who", "who"), ("mate_home", "mate_home"))),
    _t("mate_home.3", "social_classmate_home", "{who}那边，{mate_home}。",
       (("who", "who"), ("mate_home", "mate_home"))),
    _t("teacher_talk.1", "social_teacher", "{who}{teacher_talk}。",
       (("who", "who"), ("teacher_talk", "teacher_talk"))),
    _t("teacher_talk.2", "social_teacher", "在走廊上碰到{who}，{teacher_talk}。",
       (("who", "who"), ("teacher_talk", "teacher_talk"))),
    _t("family.1", "social_family", "家里{family}。", (("family", "family"),)),
    _t("family.2", "social_family", "{who}{family}。",
       (("who", "who"), ("family", "family"))),

    # ---- 兜底
    _t("generic.1", "generic", "{generic}。", (("generic", "generic"),)),
    _t("generic.2", "generic", "{generic}，别的没什么。", (("generic", "generic"),)),
)


# ================================================================ 四、细节池注册表
# 每个池是 ctx -> 候选串。只有需要看维度（科目 / 人物）的池才写成函数，
# 其余包一层常量闭包 —— 统一签名，方便校验器逐条探测。

def _const(items: Sequence[str]) -> Callable[["_Ctx"], tuple[str, ...]]:
    frozen = tuple(items)

    def _fn(_ctx: "_Ctx") -> tuple[str, ...]:
        return frozen

    return _fn


POOLS = {
    "morning": _const(MORNING),
    "weak": _const(WEAK),
    "strong": _const(STRONG),
    "flat": _const(FLAT),
    "big_break": _const(BIG_BREAK),
    "brk": _const(BREAK),
    "lunch_good": _const(LUNCH_GOOD),
    "lunch_ok": _const(LUNCH_OK),
    "lunch_bad": _const(LUNCH_BAD),
    "noon": _const(NOON),
    "pe": _const(PE),
    "evening": _const(EVENING),
    "dorm": _const(DORM),
    "night": _const(NIGHT),
    "weekend": _const(WEEKEND),
    "exam_before": _const(EXAM_BEFORE),
    "exam_after": _const(EXAM_AFTER),
    "talk": _const(TALK),
    "mate": _const(MATE),
    "mate_home": _const(MATE_HOME),
    "teacher_talk": _const(TEACHER_TALK),
    "family": _const(FAMILY),
    "generic": _const(GENERIC),
    # 维度相关：科目
    "subject_class": lambda c: ((c.subject + "课") if c.subject else "自习课",),
    # 维度相关：科目 -> 教师习惯（串味的重灾区，只认本课老师的习惯）
    "habit": lambda c: HABITS.get(c.subject, GENERIC_HABITS),
    # 维度相关：人物
    "teacher_name": lambda c: (c.teacher,),
    "who": lambda c: (c.actor,),
}


# ================================================================ 五、近用避让
class History:
    """最近用过的模板 id / 细节串，按 key 分桶。

    不可持久化、不进存档：它只影响「接下来几句怎么变」，不影响事实。
    测试里 new 一个干净的 History 就能拿到确定性输出。
    """

    __slots__ = ("window", "_used")

    def __init__(self, window: int = 5):
        self.window = max(1, int(window))
        self._used = {}

    def fresh(self, key: str, candidates: Sequence[str]) -> list[str]:
        """去掉最近用过的；抽干了就清空这桶（池子比窗口小时只能放宽）。"""
        items = [c for c in candidates if isinstance(c, str) and c]
        if not items:
            return []
        used = self._used.get(key, [])
        fresh = [c for c in items if c not in used]
        if not fresh:
            self._used[key] = []
            fresh = list(items)
        return fresh

    def mark(self, key: str, value: str) -> None:
        if not isinstance(value, str) or not value:
            return
        bucket = self._used.setdefault(key, [])
        bucket.append(value)
        if len(bucket) > self.window:
            del bucket[: len(bucket) - self.window]

    def reset(self) -> None:
        self._used.clear()

    def snapshot(self) -> dict[str, list[str]]:
        return {k: list(v) for k, v in self._used.items()}


DEFAULT_HISTORY = History()


def reset_history() -> None:
    """清空进程级近用记录（重开一局 / 测试用）。"""
    DEFAULT_HISTORY.reset()


# ================================================================ 六、上下文
@dataclass(frozen=True)
class _Ctx:
    """渲染一条事件所需要的全部维度。所有字段都有默认值 —— 脏数据也能建出来。"""
    scene: str = "generic"
    subject: str = ""            # 科目名；空串表示与科目无关
    actor: str = "同学"
    teacher: str = "老师"
    tags: frozenset = frozenset()
    emotion: float = 0.0         # 该科目的情绪（-1..1）
    fatigue: float = 0.3
    mood: float = 0.55
    stress: float = 0.3
    money: float = 420.0
    valence: float = 0.0
    rank: int = 0


def _get(obj: Any, *path: str, default: Any = None) -> Any:
    """宽容取值：dataclass / dict / 乱七八糟的输入都能走，取不到就给默认。"""
    cur = obj
    for key in path:
        if cur is None:
            return default
        if isinstance(cur, Mapping):
            cur = cur.get(key)
        else:
            cur = getattr(cur, key, None)
    return default if cur is None else cur


def _num(value: Any, default: float = 0.0) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v != v:  # NaN
        return default
    if v in (float("inf"), float("-inf")):
        return default
    return v


def _text_of(ev: Any) -> str:
    raw = getattr(ev, "text", "")
    return raw if isinstance(raw, str) else ""


def _meta_of(ev: Any) -> Mapping[str, Any]:
    meta = getattr(ev, "meta", None)
    return meta if isinstance(meta, Mapping) else {}


def _tags_of(ev: Any, state: Any) -> frozenset[str]:
    out = set()
    for src in (_get(state, "self_state", "tags", default=[]),
                _get(state, "self", "tags", default=[]),
                _meta_of(ev).get("self_tags", [])):
        if isinstance(src, (list, tuple, set, frozenset)):
            for t in src:
                if isinstance(t, str) and t.strip():
                    out.add(t.strip())
    return frozenset(out)


def _subject_of(ev: Any) -> str:
    subj = getattr(ev, "subject", None)
    if isinstance(subj, str) and subj.strip():
        return subj.strip()
    meta_subj = _meta_of(ev).get("subject")
    return meta_subj.strip() if isinstance(meta_subj, str) else ""


def _base_ctx(ev: Any, state: Any) -> _Ctx:
    subject = _subject_of(ev)
    meta = _meta_of(ev)
    emotion = 0.0
    emo_map = _get(state, "vitae", "emotion", default={})
    if isinstance(emo_map, Mapping) and subject:
        emotion = _num(emo_map.get(subject), 0.0)
    if isinstance(meta.get("subject_emotion"), (int, float)):
        emotion = _num(meta.get("subject_emotion"), emotion)
    needs = _get(state, "needs", default=None)
    return _Ctx(
        scene="generic",
        subject=subject,
        tags=_tags_of(ev, state),
        emotion=max(-1.0, min(1.0, emotion)),
        fatigue=_num(_get(needs, "fatigue", default=_get(state, "fatigue")), 0.3),
        mood=_num(_get(needs, "mood", default=_get(state, "mood")), 0.55),
        stress=_num(_get(needs, "stress", default=_get(state, "stress")), 0.3),
        money=_num(_get(needs, "money", default=_get(state, "money")), 420.0),
        valence=_num(getattr(ev, "valence", 0.0), 0.0),
        rank=int(_num(meta.get("rank"), 0)),
    )


def _npc_names(state: Any) -> list[tuple[str, str]]:
    """[(名字, 角色)]，角色只在展示与匹配时用。"""
    out = []
    npcs = _get(state, "npcs", default=[])
    if isinstance(npcs, (list, tuple)):
        for n in npcs:
            name = _get(n, "name", default="")
            role = _get(n, "role", default="")
            if isinstance(name, str) and name.strip():
                out.append((name.strip(), role.strip() if isinstance(role, str) else ""))
    return out


def _actor_name(ev: Any, state: Any, scene: str) -> str:
    actors = getattr(ev, "actors", None)
    if isinstance(actors, (list, tuple)):
        for a in actors:
            if isinstance(a, str) and a.strip():
                return a.strip()
    elif isinstance(actors, str) and actors.strip():
        return actors.strip()

    if scene == "social_teacher":
        want, fallback = ("老师", "班主任", "主任", "教师"), "老师"
    elif scene == "social_family":
        want, fallback = ("妈", "爸", "母", "父", "家", "爷", "奶", "姨", "舅"), "我妈"
    else:
        want, fallback = ("同学", "同桌", "朋友"), "同桌"
    for name, role in _npc_names(state):
        if any(w in role for w in want):
            return name
    return fallback


def _teacher_name(ev: Any, state: Any) -> str:
    """上这节课的老师叫什么。

    注意：NPCState 没有「教哪科」字段，所以**不猜**——英语课上冒出数学班主任的名字
    就是串味。只在事件自带 actors、或名单里恰好只有一位老师时才用真名。
    """
    actors = getattr(ev, "actors", None)
    if isinstance(actors, (list, tuple)):
        for a in actors:
            if isinstance(a, str) and a.strip():
                return a.strip()
    # 名单里只有一位老师也不代表这位老师教这一科：宁可用「老师」，也不用错名字。
    return "老师"


# ================================================================ 七、场景判定
def _slot_text(ev: Any) -> str:
    """slot 可能是字符串（events 传 slot.id），也可能是 clock.Slot 对象。"""
    slot = getattr(ev, "slot", "")
    if isinstance(slot, str):
        return slot.strip().lower()
    if isinstance(slot, Mapping):
        parts = [slot.get(k) for k in ("id", "name")]
        return " ".join(p.strip().lower() for p in parts if isinstance(p, str))
    if slot is not None and not isinstance(slot, (int, float, bool)):
        parts = [getattr(slot, "id", None), getattr(slot, "name", None)]
        return " ".join(p.strip().lower() for p in parts if isinstance(p, str))
    return ""


# events.py 的事件原型键 -> (场景族, 档位提示)。原型说明「这件事是什么」，
# 比 slot 说明的「这事发生在哪个时段」更具体，所以优先级更高。
_ARCH_SCENES: dict[str, tuple[str, str | None]] = {
    "class_strong": ("class", "strong"),
    "class_weak": ("class", "weak"),
    "class_drag": ("class", None),      # 拖堂：难受，但不算某科偏科
    "class_quiz": ("class", None),
    "study_homework": ("evening_study", None),
    "study_grind": ("evening_study", None),
    "study_pressure": ("evening_study", None),
    "meal_canteen": ("lunch", None),
    "meal_light": ("lunch", None),
    "life_dorm": ("dorm_talk", None),
    "life_wake": ("morning_read", None),
    # life_nap / life_phone / life_free / life_chill 不在这里：它们只说「什么事」，
    # 不说「在哪个时段」——午休还是洗漱后躺床上，得由 slot 决定，否则 21:10 会出现午休细节。
}


def _arch_hint(ev: Any) -> tuple[str, str | None]:
    """从 meta["arch"] 或 arch:xxx 标签取事件原型，返回 (场景族, 档位提示)。"""
    arch = _meta_of(ev).get("arch")
    key = arch.strip() if isinstance(arch, str) else ""
    if not key:
        tags = getattr(ev, "tags", None)
        if isinstance(tags, (list, tuple)):
            for t in tags:
                if isinstance(t, str) and t.startswith("arch:"):
                    key = t[len("arch:"):].strip()
                    break
    return _ARCH_SCENES.get(key, ("", None))


def _family_from_hint(ev: Any) -> str:
    meta = _meta_of(ev)
    for key in ("scene", "stage"):
        hint = meta.get(key)
        if isinstance(hint, str) and hint.strip():
            raw = hint.strip()
            mapped = SCENE_ALIASES.get(raw.lower()) or SCENE_ALIASES.get(raw)
            if mapped:
                return mapped
    # meta 已经点明「考前/考后」「这顿好吃/难吃」，场景族就别再让 slot 决定
    if isinstance(meta.get("exam_phase"), str) and meta["exam_phase"].strip():
        return "exam"
    if "canteen" in meta or (isinstance(meta.get("quality"), (str, int, float))
                             and not isinstance(meta.get("quality"), bool)):
        return "lunch"
    arch_family, _tier = _arch_hint(ev)
    if arch_family:
        return arch_family
    return ""


def _family_from_slot(slot: str) -> str:
    if not slot:
        return ""
    if slot in _SLOT_EXACT:
        return _SLOT_EXACT[slot]
    for prefix, family in _SLOT_PREFIX:
        if slot.startswith(prefix):
            return family
    for keys, family in _SLOT_RULES:
        for k in keys:
            if k in slot:
                return family
    return ""


def _family_from_kind(ev: Any) -> str:
    kind = getattr(ev, "kind", "")
    tags = getattr(ev, "tags", None)
    words = [kind if isinstance(kind, str) else ""]
    if isinstance(tags, (list, tuple)):
        words.extend(t for t in tags if isinstance(t, str))
    blob = " ".join(words)
    if any(w in blob for w in ("考试", "成绩", "月考")):
        return "exam"
    if any(w in blob for w in ("制度", "违纪", "约谈")):
        return "talked"
    if any(w in blob for w in ("人际", "关系", "社交", "同学")):
        return "social"
    if any(w in blob for w in ("课堂", "上课")):
        return "class"
    # 学业/身体/生活这类 kind 只说明主题，不说明场合：交给 slot 判
    return ""


def _class_tier(ctx: _Ctx, ev: Any) -> str:
    tier = _meta_of(ev).get("tier") or _meta_of(ev).get("subject_tier")
    if isinstance(tier, str):
        t = tier.strip().lower()
        if t in ("weak", "弱", "hate", "差", "bad"):
            return "weak"
        if t in ("strong", "强", "love", "好", "good"):
            return "strong"
        if t in ("flat", "中性", "ok", "neutral"):
            return "flat"
    if ctx.emotion <= -0.2:
        return "weak"
    if ctx.emotion >= 0.2:
        return "strong"
    return "flat"


def _lunch_tier(ctx: _Ctx, ev: Any, r: random.Random) -> str:
    """定这顿的档位：meta 说了就听 meta（字符串档位或 0~1 的浮点都认）。"""
    meta = _meta_of(ev)
    quality = meta.get("quality") or meta.get("tier")
    canteen = meta.get("canteen")
    if quality is None and isinstance(canteen, Mapping):
        quality = canteen.get("quality")
    if isinstance(quality, bool):
        quality = None
    if isinstance(quality, (int, float)):
        qv = float(quality)
        if qv >= 0.66:
            return "good"
        if qv <= 0.34:
            return "bad"
        return "ok"
    if isinstance(quality, str):
        q = quality.strip().lower()
        if q in ("good", "好", "好吃", "不错", "丰盛"):
            return "good"
        if q in ("bad", "难吃", "差", "凑合", "糟"):
            return "bad"
        if q in ("ok", "一般", "还行", "普通"):
            return "ok"
    money = ctx.money
    if money < 120:
        pairs = [("bad", 5.0), ("ok", 3.5), ("good", 1.0)]
    elif money < 220:
        pairs = [("ok", 4.0), ("bad", 2.0), ("good", 2.0)]
    else:
        pairs = [("good", 3.0), ("ok", 4.0), ("bad", 1.5)]
    try:
        return weighted(r, pairs)
    except Exception:  # noqa: BLE001 - 极端情况下也别炸
        return "ok"


def _exam_phase(ev: Any) -> str:
    phase = _meta_of(ev).get("exam_phase")
    if isinstance(phase, str):
        p = phase.strip().lower()
        if p in ("before", "前", "考前", "pre"):
            return "exam_before"
        if p in ("after", "后", "考后", "post", "done"):
            return "exam_after"
    ev_tags = getattr(ev, "tags", None)
    blob = _text_of(ev)
    if isinstance(ev_tags, (list, tuple)):
        blob += " " + " ".join(t for t in ev_tags if isinstance(t, str))
    if any(w in blob for w in ("成绩", "名次", "排名", "发下来", "出分", "对答案", "错题")):
        return "exam_after"
    return "exam_before"


def _is_home_event(ev: Any) -> bool:
    """这条事件是不是发生在家里（放学后 / 周末）。

    先看 meta 上的 home / free_time 标记（world.on_slot 打上去的），再看 slot 名。
    两个都拿不到就当在说学校——宁可话术保守，也不凭空把校内的事说成在家。
    """
    try:
        meta = getattr(ev, "meta", None)
        if isinstance(meta, Mapping):
            if meta.get("home") is True or meta.get("free_time") is True:
                return True
            if str(meta.get("scene") or "") in ("home", "家里"):
                return True
        slot = _slot_text(ev)
        return slot.startswith("free_") or slot.startswith("home_")
    except Exception:  # noqa: BLE001
        return False


def detect_scene(ev: Any, state: Any = None, rng: random.Random | None = None) -> str:
    """判定这条事件该用哪个场景的模板。

    顺序：meta["scene"] 里写死的具体场景 > 场景族别名 > slot 关键字 >
    kind/tags 兜底。任何一环炸掉都退到 generic。
    """
    try:
        r = rng if isinstance(rng, random.Random) else _default_rng(ev, state)
        ctx = _base_ctx(ev, state)
        family = _family_from_hint(ev)
        if family in SCENE_POOLS:      # meta 直接给了具体场景，照用
            return family
        _arch_family, tier_hint = _arch_hint(ev)
        kind_family = _family_from_kind(ev)
        slot_family = _family_from_slot(_slot_text(ev))
        if not family:
            # 事件类型比场合更硬：人际/制度/考试是「这件事本身」，
            # slot 只是它发生的背景。反之 学业/生活 这类 kind 只有主题，
            # 场合（课间/晚自习/午餐）才是场景来源。
            if kind_family in ("exam", "talked", "social"):
                family = kind_family
            elif kind_family == "class" and ctx.subject:
                family = kind_family
        if not family:
            family = slot_family
        if not family:
            family = kind_family
        if not family:
            actors = getattr(ev, "actors", None)
            if isinstance(actors, (list, tuple)) and actors:
                family = "social"     # 有出场人物但什么都没说：按人际事件算
        if family == "class":
            if ctx.subject == "体育":
                return "pe"      # 体育课有自己的细节池，别走「讲台上的老师」那套
            return "class_" + (tier_hint or _class_tier(ctx, ev))
        if family == "lunch":
            return "lunch_" + _lunch_tier(ctx, ev, r)
        if family == "exam":
            return _exam_phase(ev)
        if family == "social":
            names = _npc_names(state)
            probe = _actor_name(ev, state, "social_classmate")
            role = ""
            for name, rl in names:
                if name == probe:
                    role = rl
                    break
            actors = getattr(ev, "actors", None)
            extra = " ".join(a for a in (actors if isinstance(actors, (list, tuple)) else [])
                             if isinstance(a, str))
            blob = role + " " + extra
            if any(w in blob for w in ("老师", "班主任", "教师", "主任")):
                return "social_teacher"
            if any(w in blob for w in ("妈", "爸", "母", "父", "家", "爷", "奶", "姨", "舅")):
                return "social_family"
            if _is_home_event(ev):
                # 人不在学校：同学之间只剩微信/电话/约出去，
                # 不能让「下课」「小卖部」「传纸条」混进来
                return "social_classmate_home"
            return "social_classmate"
        if family in ("morning_read", "big_break", "break", "noon_rest", "pe",
                      "evening_study", "dorm_talk", "late_night", "weekend", "talked"):
            return family
        return "generic"
    except Exception:  # noqa: BLE001 - 场景判定也不许把异常抛出去
        return "generic"


# ================================================================ 八、渲染
_TOKEN_RE = re.compile(r"[{]([A-Za-z_][A-Za-z0-9_]*)[}]")

_FALLBACK_LINES = ("就那么过去了。", "没什么特别的。", "还行吧。", "一天过了一半。")


def _default_rng(ev: Any, state: Any) -> random.Random:
    """默认随机源：世界种子 + 事件坐标。同一件事重复渲染走同一条流。"""
    seed = _num(_get(state, "meta", "seed", default=0), 0)
    try:
        return rng_for(
            int(seed), "voice",
            getattr(ev, "at", ""),
            _slot_text(ev),
            getattr(ev, "kind", ""),
            _subject_of(ev),
            _text_of(ev)[:24],
        )
    except Exception:  # noqa: BLE001
        return random.Random(0)


def _fill(text: str, values: Mapping[str, str]) -> str:
    def repl(m: "re.Match[str]") -> str:
        v = values.get(m.group(1))
        return v if isinstance(v, str) and v else m.group(0)

    return _TOKEN_RE.sub(repl, text)


def _tpl_applicable(tpl: Template, ctx: _Ctx) -> bool:
    if tpl.subjects and (ctx.subject or "") not in tpl.subjects:
        return False
    if tpl.need_tags and not (set(tpl.need_tags) & set(ctx.tags)):
        return False
    return True


def _tpl_weight(tpl: Template, ctx: _Ctx) -> float:
    w = max(0.01, float(tpl.weight))
    for tag in tpl.boost_tags:
        if tag in ctx.tags:
            w *= 2.5
    return w


def _pick_template(scene: str, ctx: _Ctx, r: random.Random,
                   hist: History) -> Template | None:
    pool = [t for t in TEMPLATES if t.scene == scene]
    if not pool:
        return None
    cands = [t for t in pool if _tpl_applicable(t, ctx)] or pool
    key = "tpl:" + scene
    fresh_ids = set(hist.fresh(key, [t.id for t in cands]))
    picked_pool = [t for t in cands if t.id in fresh_ids] or cands
    pairs = [(t, _tpl_weight(t, ctx)) for t in picked_pool]
    try:
        chosen = weighted(r, pairs)
    except Exception:  # noqa: BLE001
        chosen = picked_pool[0]
    hist.mark(key, chosen.id)
    return chosen


def _pick_detail(pool_name: str, ctx: _Ctx, r: random.Random, hist: History) -> str:
    fn = POOLS.get(pool_name)
    if fn is None:
        return ""
    try:
        items = [x for x in fn(ctx) if isinstance(x, str) and x.strip()]
    except Exception:  # noqa: BLE001
        return ""
    if not items:
        return ""
    key = "pool:" + pool_name + ":" + (ctx.subject or "-")
    fresh = hist.fresh(key, items)
    if not fresh:
        return ""
    value = fresh[r.randrange(len(fresh))]
    hist.mark(key, value)
    return value


# 收尾句的场景限制：有些话只在某些场合说得出口。
CLOSER_SCENES = {
    "夜猫子": frozenset({"late_night", "dorm_talk", "morning_read"}),
    "数学恐惧": frozenset({"class_weak", "class_strong", "class_flat"}),
}


def _closer_pools(ctx: _Ctx) -> list[str]:
    keys = []
    for tag in ("夜猫子", "摆烂中", "粘人"):
        if tag in ctx.tags:
            allowed = CLOSER_SCENES.get(tag)
            if allowed is not None and ctx.scene not in allowed:
                continue
            keys.append(tag)
    if "数学恐惧" in ctx.tags and ctx.subject == "数学":
        keys.append("数学恐惧")
    if ctx.fatigue >= 0.62:
        keys.append("tired")
    if ctx.stress >= 0.65:
        keys.append("stress")
    return keys


def _pick_closer(ctx: _Ctx, r: random.Random, hist: History) -> str:
    """40% 概率挂一句语气收尾；不是每句都挂，否则整段像在念台词。"""
    keys = _closer_pools(ctx)
    if not keys:
        return ""
    if r.random() >= 0.4:
        return ""
    key = keys[r.randrange(len(keys))]
    items = [c for c in CLOSERS.get(key, ()) if isinstance(c, str) and c]
    if not items:
        return ""
    fresh = hist.fresh("closer:" + key, items)
    if not fresh:
        return ""
    chosen = fresh[r.randrange(len(fresh))]
    hist.mark("closer:" + key, chosen)
    return chosen


def _render(ev: Any, state: Any, rng: random.Random | None,
            history: History | None, scene: str | None) -> str:
    hist = history if isinstance(history, History) else DEFAULT_HISTORY
    r = rng if isinstance(rng, random.Random) else _default_rng(ev, state)

    base = _base_ctx(ev, state)
    if isinstance(scene, str) and scene in SCENE_POOLS:
        scene_name = scene
    else:
        scene_name = detect_scene(ev, state, r)
    ctx = replace(
        base,
        scene=scene_name,
        actor=_actor_name(ev, state, scene_name),
        teacher=_teacher_name(ev, state),
    )

    tpl = _pick_template(scene_name, ctx, r, hist)
    if tpl is None:
        return ""

    allowed = SCENE_POOLS.get(scene_name, frozenset())
    values = {}
    for token, pool_name in tpl.slots:
        if pool_name not in allowed:
            # 越界（理论上校验器已经拦住）：宁可不渲染，也不串味
            return ""
        value = _pick_detail(pool_name, ctx, r, hist)
        if not value:
            return ""
        values[token] = value

    text = _fill(tpl.text, values)
    if _TOKEN_RE.search(text):      # 还有没填上的槽，别交出去
        return ""

    closer = _pick_closer(ctx, r, hist)
    if closer:
        text = text.rstrip() + closer
    return text


def _minimal(ev: Any) -> str:
    """最短兜底：不需要任何槽，绝不会再失败。"""
    try:
        at = getattr(ev, "at", "")
        idx = len(at) % len(_FALLBACK_LINES) if isinstance(at, str) else 0
        return _FALLBACK_LINES[idx]
    except Exception:  # noqa: BLE001
        return _FALLBACK_LINES[0]


def render(ev: Any, state: Any = None, *,
           rng: random.Random | None = None,
           history: "History | None" = None,
           scene: str | None = None) -> str:
    """把一条 LifeEvent 渲染成人话。**永不抛异常**。

    参数
    ----
    ev      : LifeEvent（也接受任何有 at/slot/kind/subject/actors/valence/text 的对象）。
    state   : WorldState（也接受 dict）。缺字段一律按默认值走。
    rng     : 注入的随机源；不给就按 state.meta.seed 与事件坐标派生。
    history : 注入的近用记录；不给就用进程级默认桶。
    scene   : 强制指定场景（引擎/测试想钉死场景时用）。

    返回一句中文，末尾带标点；最差退化成最短兜底句。
    """
    try:
        text = _render(ev, state, rng, history, scene)
        if isinstance(text, str) and text.strip():
            return text.strip()
    except Exception:  # noqa: BLE001 - 表达层永远不许把异常抛给引擎
        pass
    return _minimal(ev)


# ================================================================ 九、校验
_PROBE_SUBJECTS = ("", "数学", "语文", "英语", "物理", "化学", "生物",
                   "政治", "历史", "地理", "体育", "音乐", "美术", "信息")
_PROBE_TAGSETS = (frozenset(), frozenset({"夜猫子"}), frozenset({"摆烂中"}),
                  frozenset({"数学恐惧"}), frozenset({"粘人"}))
_PROBE_BASES = (
    _Ctx(),
    _Ctx(fatigue=0.9, stress=0.9, mood=0.2, money=60.0),
    _Ctx(fatigue=0.0, stress=0.1, mood=0.9, money=800.0),
)


def _probe_ctxs(scene: str) -> list[_Ctx]:
    out = []
    for subj in _PROBE_SUBJECTS:
        for tags in _PROBE_TAGSETS:
            for base in _PROBE_BASES:
                out.append(replace(base, scene=scene, subject=subj,
                                   actor="同桌", teacher="老师", tags=tags))
    return out


def validate_templates() -> list[str]:
    """静态校验模板与细节池对齐。返回问题列表，空列表 = 全绿。

    查的是「串味」这一类结构性问题，不查文笔：
    - 模板 id 重复；
    - 模板里的占位没在 slots 里声明，或 slots 声明了模板里没有的占位；
    - slots 指向不存在的池；
    - 池不在该场景的白名单里（跨维度）；
    - 池在某些维度下抽不出东西（那会退化成兜底句）；
    - 用了感叹号（文风规则：不要每句都感叹）。
    """
    problems = []
    seen = set()
    for tpl in TEMPLATES:
        if tpl.id in seen:
            problems.append("模板 id 重复：" + tpl.id)
        seen.add(tpl.id)
        if tpl.scene not in SCENE_POOLS:
            problems.append(tpl.id + "：未知场景 " + tpl.scene)
            continue
        if "！" in tpl.text or "!" in tpl.text:
            problems.append(tpl.id + "：模板里有感叹号（文风规则）")
        declared = [tok for tok, _p in tpl.slots]
        if len(declared) != len(set(declared)):
            problems.append(tpl.id + "：slots 里有重复占位")
        referenced = set(_TOKEN_RE.findall(tpl.text))
        for tok in referenced - set(declared):
            problems.append(tpl.id + "：占位 " + tok + " 没有声明池")
        for tok in set(declared) - referenced:
            problems.append(tpl.id + "：声明了 " + tok + " 但模板里没用到")
        allowed = SCENE_POOLS[tpl.scene]
        for _tok, pool_name in tpl.slots:
            if pool_name not in POOLS:
                problems.append(tpl.id + "：未知细节池 " + pool_name)
                continue
            if pool_name not in allowed:
                problems.append(tpl.id + "：池 " + pool_name +
                                " 不在场景 " + tpl.scene + " 的白名单里（会串味）")

    used_pools = {p for tpl in TEMPLATES for _tok, p in tpl.slots}
    for scene in SCENE_POOLS:
        ctxs = _probe_ctxs(scene)
        for tpl in (t for t in TEMPLATES if t.scene == scene):
            if any(_tpl_applicable(tpl, c) for c in ctxs):
                continue
            probe = replace(ctxs[0], tags=frozenset(tpl.need_tags)) if tpl.need_tags else None
            if probe is not None and _tpl_applicable(tpl, probe):
                continue
            problems.append(tpl.id + "：没有任何上下文能命中它（硬门写死了？）")
        for pool_name in (SCENE_POOLS[scene] & used_pools):
            fn = POOLS.get(pool_name)
            if fn is None:
                continue
            for ctx in ctxs:
                try:
                    items = [x for x in fn(ctx) if isinstance(x, str) and x.strip()]
                except Exception as exc:  # noqa: BLE001
                    problems.append("池 " + pool_name + " 抛异常：" + str(exc))
                    break
                if not items:
                    problems.append("池 " + pool_name + " 在 科目=" +
                                    (ctx.subject or "-") + " 下是空的")
                    break
    return problems
