# -*- coding: utf-8 -*-
"""sim/relations.py —— NPC 关系网：人情债 / 记恨 / 偏爱 / 冲突四级

职责（架构文档五点五节 sim/relations.py 的签名合同）：

- `ensure_roster()`：首次生成 6~8 个 NPC（同桌、死党、班长、班主任、妈妈，
  外加隔壁班同学 / 食堂阿姨 / 宿管里随机 1~3 个），各有 base 立场。
- `maybe_event()`：时段级的人际互动抽样（借作业、借钱、帮忙、被比较、被出卖…）。
- `daily_drift()`：日结漂移——**人情债随时间淡化**，**记恨在冷战里发酵**，
  偏爱会淡，亲密度向角色基线回归，冷战久了有概率自然降温。
- `escalate()` / `reconcile()`：冲突升级一级 / 和解一级，都带触发条件与冷却。

冷却怎么存：models.py 的 NPCState 没有专门的冷却字段（合同不改），
所以冷却标记写进 `npc.memory`，形如 `"冲突@2026-12-12T10:00:00"`；
时间基准取 `state.meta.last_tick`（回放一致），取不到才退回系统时间。
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 包内加载优先；单测/冒烟把插件目录放进 sys.path 时退回绝对导入
try:
    from ..core.models import (
        GENDER_FEMALE, GENDER_MALE, ROLE_USER, USER_NPC_ID, USER_NPC_NAME,
        LifeEvent, NPCState, WorldState, is_user_npc, normalize_gender, pronoun_of,
    )
    from ..core import clock
    from ..core.rng import chance, rng_for, weighted
    from . import game_flavor
except ImportError:  # pragma: no cover - 单测/冒烟以插件目录为根
    from core.models import (
        GENDER_FEMALE, GENDER_MALE, ROLE_USER, USER_NPC_ID, USER_NPC_NAME,
        LifeEvent, NPCState, WorldState, is_user_npc, normalize_gender, pronoun_of,
    )
    from core import clock
    from core.rng import chance, rng_for, weighted
    from sim import game_flavor


# ---------------------------------------------------------------- 常量

# ---------------------------------------------------------------- 性别与亲近上限
#
# 主角是女高中生。跟谁走得近，这件事必须按性别分档，否则推演几天就会出现
# 「跟某个男同学亲密 0.8」这种既不合设定也不合现实的关系。
#
# 分档只做两件事：
#   1. 亲近度**天花板**不同——女同学可以高到 0.95，男同学压在 0.30 以下（点头之交）；
#   2. 挑人时**权重**不同——同一个时段，女同学被抽到的概率显著高于男同学。
# 「用户」不受这一档限制：用户是主人 / 对话对象，本来就该是最亲近的那一条。

#: 亲近度上限：女同学 / 男同学 / 用户
CLOSENESS_CAP_FEMALE = 0.95
CLOSENESS_CAP_MALE = 0.30
CLOSENESS_CAP_USER = 0.97
#: 挑人时的性别权重（乘在权重上，不改亲近度本身）
GENDER_PICK_WEIGHT = {GENDER_FEMALE: 1.0, GENDER_MALE: 0.35}

#: 冲突升级冷却（小时）与和解冷却（小时）
ESCALATE_COOLDOWN_H = 6.0
RECONCILE_COOLDOWN_H = 12.0
#: 记载冷却标记的前缀
MARK_CONFLICT = "冲突@"
MARK_RECONCILE = "和解@"

#: 人情债每天淡化比例（半衰期约 28 天）
DEBT_DECAY = 0.965
#: 记恨在冲突里每天发酵的量
GRUDGE_FERMENT = {2: 0.020, 3: 0.026, 1: 0.008}
#: 没有冲突时记恨的自然消退（慢一点：记恨本来就比人情债耐久）
GRUDGE_DECAY = 0.97

#: 触发「升级」所需的记恨门槛。定 0.30 是实测出来的：0.42 在 90 天里一次都不触发，
#: 冲突机制会形同虚设；0.30 大约一个月能闹到一次，正好压在「偶发」的密度上。
ESCALATE_GRUDGE = 0.30

#: 各时段发生人际事件的概率
SLOT_CHANCE = {
    "class": 0.05, "break": 0.24, "meal": 0.18, "rest": 0.04,
    "study": 0.10, "free": 0.20, "sleep": 0.0,
}

#: 角色在某类时段是否「在场」（用于挑人）
#: 「用户」不在教室里：只在放学后、自由时段与午休出现（隔着手机 / 回到家）。
_ROLE_AFFINITY = {
    "class": ("同桌", "班长", "班主任", "隔壁班同学"),
    "study": ("同桌", "班长", "班主任"),
    "break": ("同桌", "死党", "隔壁班同学", "食堂阿姨", "宿管"),
    "meal": ("同桌", "死党", "食堂阿姨", "隔壁班同学"),
    "free": ("同桌", "死党", "宿管", "隔壁班同学", ROLE_USER),
    "rest": ("同桌", "妈妈", ROLE_USER),
    "sleep": ("妈妈",),
}

#: 角色基线亲密度（daily_drift 往这里回归）
_BASE_CLOSENESS = {
    "同桌": 0.55, "死党": 0.65, "班长": 0.42, "班主任": 0.30,
    "妈妈": 0.78, "隔壁班同学": 0.24, "食堂阿姨": 0.36, "宿管": 0.28,
    ROLE_USER: 0.90,          # 最亲近的那一条：漂移也往高位回归
}

#: 名单模板：前 5 个必选，后 3 个按种子抽 1~3 个，合计 6~8 人（用户另算，见 USER_SPEC）
#:
#: gender 不是装饰：它决定亲近上限与挑人权重（见 CLOSENESS_CAP_*）。
#: 主角是女生，所以同桌/死党/班长/班主任都设成女性（本来就该有几个能说心里话的人），
#: 只留一个「隔壁班同学」是男生——这位跟主角只能是点头之交，上限压在 0.30 以下。
_ROSTER_SPEC: Tuple[Dict[str, Any], ...] = (
    {"id": "deskmate", "role": "同桌", "gender": GENDER_FEMALE,
     "names": ("林小雨", "何佳", "周予安", "陈默", "许知远"),
     "closeness": 0.58, "debt": 0.12, "favor": 0.10},
    {"id": "buddy", "role": "死党", "gender": GENDER_FEMALE,
     "names": ("阿真", "小满", "乐子", "大橙", "泡泡"),
     "closeness": 0.65, "debt": 0.15},
    {"id": "monitor", "role": "班长", "gender": GENDER_FEMALE,
     "names": ("苏一诺", "程雨桐", "徐清", "郑玥"),
     "closeness": 0.42, "favor": 0.08},
    {"id": "teacher", "role": "班主任", "gender": GENDER_FEMALE,
     "names": ("王丽华", "李秀梅", "赵红", "陈静"),
     "closeness": 0.30, "favor": 0.22, "grudge": 0.05},
    {"id": "mom", "role": "妈妈", "gender": GENDER_FEMALE,
     "names": ("妈妈",), "closeness": 0.78, "favor": 0.45},
    {"id": "outsider", "role": "隔壁班同学", "gender": GENDER_MALE,
     "names": ("罗嘉", "沈亦然", "蒋一帆"),
     "closeness": 0.20},
    {"id": "auntie", "role": "食堂阿姨", "gender": GENDER_FEMALE,
     "names": ("张阿姨", "刘姨", "王阿姨"),
     "closeness": 0.36, "favor": 0.15},
    {"id": "warden", "role": "宿管", "gender": GENDER_FEMALE,
     "names": ("李阿姨", "孙阿姨", "周姨"),
     "closeness": 0.28, "grudge": 0.02, "boarding_only": True},
)

#: 「用户」这一条：不是同班同学，是正在跟她说话的这个人（主人 / 对话对象）。
#: 开局就最亲近（closeness 高）、偏爱也不低，但没有「欠债」也没有「记恨」——
#: 跟主人之间不该靠人情债维系。性别留空：用户是谁，不由推演替用户决定。
USER_SPEC: Dict[str, Any] = {
    "id": USER_NPC_ID, "role": ROLE_USER, "gender": "",
    "names": (USER_NPC_NAME,),
    "closeness": 0.92, "debt": 0.0, "grudge": 0.0, "favor": 0.30,
}

#: 互动模板。roles=None 表示谁都能触发；w 是相对权重（越小越少见）
_INTERACTIONS: Tuple[Dict[str, Any], ...] = (
    {"key": "borrow_homework", "roles": ("同桌", "班长", "死党"), "w": 1.6,
     "valence": 0.10, "debt": 0.10, "closeness": 0.02,
     "texts": ("{n}把作业本推过来，又用手压住一半：「改两道就行，别连错的地方都一样。」",
               "我朝{n}伸手要作业，{n}头都没抬，把本子从桌肚底下顺了过来。",
               "课代表催作业催到第三排，{n}把本子往我这边一推：「快点，被老班看见我也完蛋。」"),
     # 在家只能隔着手机问，不能「推过来」
     "home_texts": ("找{n}要了作业的照片，抄到第三题发现{g}把中间的步骤拍糊了，只能连蒙带猜。",
                    "{n}把答案拍过来，后面跟了一句：「最后一道我也编的，你别全信。」",
                    "跟{n}说练习册忘带回家了，{n}很快拍了张照片，还先发来一个我明天要挨骂的表情包。")},
    {"key": "lend_money", "roles": ("死党", "同桌"), "w": 0.8,
     "valence": 0.05, "debt": 0.18, "money": 20.0, "mood": 0.03,
     "texts": ("{n}从笔袋夹层摸出二十块塞过来：「先拿着，下周发了零花钱再还。」",
               "我买练习册还差二十，话还没说完，{n}已经把一张皱巴巴的票子拍在柜台上。",
               "小卖部结账时差二十，{n}替我把钱付了：「利息是一根烤肠，今天就要。」"),
     "home_texts": ("{n}发来个红包，我点开一看二十块，底下消息跟着弹出来：「买练习册的，别拿去买奶茶。」",
                    "{n}转账过来二十块，备注写了四个字：‘买书，记得还。’")},
    {"key": "help_out", "roles": ("同桌", "班长", "死党", "食堂阿姨"), "w": 1.2,
     "valence": 0.15, "debt": -0.08, "closeness": 0.03, "mood": 0.04,
     "texts": ("帮{n}带了一份饭，{n}接过餐盘第一句是：「鸡腿没偷吃吧？」",
               "{n}被老师叫去办公室，我替{g}把黑板擦了，粉笔灰落了一袖口。",
               "{n}值日扫到一半肚子疼，我把扫把接过来：「去厕所，剩下的我来。」"),
     "home_texts": ("{n}说作业忘带回去了，我把拍好的笔记一张张发过去，最后一张故意留了个角没拍全。",
                    "{n}在群里被人追问怎么没做值日，我回了一句：‘{g}今天扫地扫到低血糖。’其实{g}只是去打饭了。")},
    {"key": "chat", "roles": None, "w": 2.4,
     "valence": 0.12, "closeness": 0.02, "mood": 0.05,
     # 不写「课间」：这条可能在放学后/周末（在家）触发，写死就穿帮了
     "texts": ("{n}戳了戳我胳膊，让我看她新换的头像，结果是刚才偷拍我打哈欠的那张。",
               "{n}问我中午吃什么，我说随便，结果我们对着三个窗口从头转到尾。",
               "老师让大家安静，{n}憋了半分钟，用笔帽敲桌子，敲的正好是下课铃的节奏。",
               "{n}神神秘秘让我伸手，我还以为有糖，结果被塞了一小团刚用完的橡皮屑。",
               "{n}把课本立起来，上面贴着一张画了鬼脸的便利贴，我差点笑出声。",
               "{n}非要给我看手相，捏着我的手指头看了半天，说我这周命里缺一顿火锅。"),
     "home_texts": ("{n}发来一张刚拍的晚饭照片，我回了个流口水，{n}说：‘馋着吧，就给你看看。’",
                    "跟{n}在微信上聊了两句，越聊越离谱，{n}最后发来一个丑到我不知道怎么回的表情包，我反手存了。",
                    "{n}发消息来问我今天怎么样，我回：‘还活着。’{n}秒回：‘那就算赢了。’")},
    {"key": "favored", "roles": ("班主任", "妈妈"), "w": 1.0,
     "valence": 0.22, "favor": 0.08, "closeness": 0.02, "mood": 0.05,
     "texts": ("{n}举着我那张只写对一半的练习册问这是谁做的，听我说完，{n}说了句：「比抄来的强。」",
               "{n}在走廊叫住我，把一袋橘子塞过来：「别在教室剥，味儿太大。」",
               "我在客厅听见{n}跟人说我最近写字变工整了，挂了电话却只问我晚饭够不够吃。",
               "{n}翻到作业本上我多订正的那道题，在旁边画了个歪歪扭扭的星，又划掉，改成了「可以」。",
               "{n}本来绷着脸念卫生扣分名单，念到我忽然停了一下：「你桌子底下那团纸是我掉的，不算你的。」")},
    {"key": "compared", "roles": ("班长", "班主任", "妈妈", "隔壁班同学"), "w": 1.2,
     "valence": -0.30, "grudge": 0.06, "closeness": -0.02, "stress": 0.05,
     "texts": ("课间发零食的时候，{n}忽然提起隔壁班有人在竞赛拿了奖，话题绕了半圈又回到我上次那几分。",
               "我刚说这次物理有两道题不会，{n}立刻接了一句：「有的人上课睡觉还能及格呢。」",
               "有人夸我这次黑板报画得不错，{n}在旁边补了一句：‘她那点心思全花在画画上了。’"),
     "home_texts": ("{n}一边削苹果一边说楼上谁谁又考了多少，苹果削得特别薄，我知道这话还没说完。",
                    "{n}问我这周五六张卷子写完没有，又补了一句：‘不是我要催，是群里都发成绩单了。’",
                    "{n}刷着手机突然念出邻居家孩子的分数，念完也没抬头，只把茶几上的果盘往我这边推了推。")},
    {"key": "betrayed", "roles": ("同桌", "死党", "班长"), "w": 0.35,
     "valence": -0.50, "grudge": 0.12, "closeness": -0.08, "stress": 0.08,
     "texts": ("我小声跟{n}说怕被老师点名，不到下课，后排已经有人学着我刚才的语气笑了。",
               "老师问是谁把后排桌子挪歪的，{n}抬手指了指我，我明明看见{g}刚才自己拿脚在踢。",
               "跟{n}吐槽了一句作业多，转头班主任就找我聊学习状态，原话一个标点都没改。",
               "{n}借了我的订正本，还回来时夹在里头的小纸条不见了，下午班会上被原封不动念了出来。")},
    {"key": "asked_score", "roles": ("妈妈", "班主任"), "w": 0.9,
     "valence": -0.15, "stress": 0.05, "grudge": 0.02,
     "texts": ("{n}打电话来，先问吃饭没有，绕了两句还是问到最近考得怎么样。",
               "出分那天，{n}发来一条消息：「多少？」我盯着那两个字看了半天，回了个表情。",
               "{n}看见我卷子上的红叉，眉头先皱起来，最后只说了句：‘晚上想吃什么？’")},
)

#: 跟「用户」的互动：只有用户这一条会触发。没有暧昧、没有肢体，全是说话。
#: 为什么单独列：用户的 role 是「用户」不是同学，塞进 _INTERACTIONS 的 roles 里
#: 会让「借作业」「出卖」这类同学间的事也落到用户头上，串味。
_USER_INTERACTIONS: Tuple[Dict[str, Any], ...] = (
    {"key": "user_chat", "roles": (ROLE_USER,), "w": 2.6,
     "valence": 0.20, "closeness": 0.015, "mood": 0.06,
     "texts": ("碰到件好笑的事，我第一反应是拍下来发给{n}，又怕太吵，在输入框里留了个草稿。",
               "睡前翻了翻和{n}的聊天记录，停在某个表情包上来回看了两遍，自己也没忍住笑。",
               "{n}问我今天怎么样，我打了半屏又删掉，最后发了句：‘还行，有件破事等会儿跟你讲。’")},
    {"key": "user_praise", "roles": (ROLE_USER,), "w": 1.5,
     "valence": 0.32, "favor": 0.05, "closeness": 0.02, "mood": 0.08,
     "texts": ("被{n}夸了一句，我回了个‘少来’，手机扣在桌上又翻过来看了一遍。",
               "{n}说我最近总算干了点正事，我嘴上反驳，心里那点得意没藏住。")},
    {"key": "user_comfort", "roles": (ROLE_USER,), "w": 1.1,
     "valence": 0.26, "closeness": 0.02, "mood": 0.07, "stress": -0.03,
     "texts": ("{n}说考砸了天又没塌，我嘴硬说本来就知道，转头把那张卷子塞到了抽屉最底下。",
               "{n}让我别老盯着分数，我嗯了一声，又补了一句‘下次万一呢’，说完自己先笑了。")},
    {"key": "user_ask_score", "roles": (ROLE_USER,), "w": 0.9,
     "valence": -0.12, "stress": 0.02, "closeness": 0.01,
     "texts": ("{n}问起考试，我把卷子折成四折塞进抽屉：‘先让我吃完这口饭。’",
               "被{n}问到分，我先报了个‘还行’，后来才发现我们俩说的根本不是同一科。")},
)

#: 负面互动（可能触发冲突升级）
_NEGATIVE_KEYS = ("compared", "betrayed", "asked_score")

#: 抽样池：同学间的互动 + 只有用户能触发的互动
_ALL_INTERACTIONS: Tuple[Dict[str, Any], ...] = _INTERACTIONS + _USER_INTERACTIONS

#: 冲突四级的话术：(文本, valence)
_LEVEL_TEXT: Dict[int, Tuple[str, float]] = {
    1: ("跟{n}之间有点别扭，说话都绕着走", -0.30),
    2: ("跟{n}彻底冷战了，一天没搭话", -0.55),
    3: ("跟{n}把话摊开了，当场吵了一架", -0.75),
}


# 固定角色有自己的生活口吻；不让同一句“看手相/塞零食”轮到妈妈或班主任来说。
_ROLE_TEXTS: Dict[Tuple[str, str], Tuple[str, ...]] = {
    ("妈妈", "chat"): (
        "妈妈端着刚切好的苹果在门口探了个头：‘吃完把盘子送出来，别又搁桌角。’",
        "妈妈在厨房喊我全名，我鞋都没穿好就跑过去，她指着够不着的柜门：‘没事，来垫个脚。’",
        "给妈妈发消息说晚点吃，她回了条语音，前半段在跟锅铲抢声音，最后只听清一句：‘给你留了菜。’",
    ),
    ("妈妈", "favored"): (
        "妈妈把我扔在椅背上的外套抖开挂好，嘴上念着‘多大的人了’，兜里却塞了两颗我爱吃的糖。",
        "我随口说想吃炸串，妈妈嫌那东西脏，晚上却拎回来一袋，报账的时候少说了十块。",
        "我对着草稿纸烦得直转笔，妈妈没劝，只把电视声音关小，过了会儿放了一杯温牛奶在我手边。",
    ),
    ("班主任", "chat"): (
        "班主任从后门进来，顺手把歪掉的扫把扶正，又瞟了一眼我桌肚里露出半截的课外书，没说话。",
        "班主任拿着保温杯经过我座位，停下看了眼我草稿纸上的小人：‘画得挺像，就是别让它挡着题。’",
        "班主任把一摞卷子放讲台上，在最上面那张背面写了个大大的‘急’，写完自己先笑了：‘急也没用，发吧。’",
    ),
    ("班主任", "favored"): (
        "班主任把我订正过的作业本翻了两遍，还回来时多了一句：‘字还是飞，题倒是自己重算过了。’",
        "午休时班主任把我叫到走廊，我还以为要挨批，她只递来一盒润喉糖：‘你同桌说你嗓子哑了，别老靠喊。’",
        "我在本子上随手画的涂鸦，班主任批作业时看到了，在旁边画了个歪嘴笑脸，没扣我的分。",
    ),
    ("食堂阿姨", "chat"): (
        "张阿姨打菜时认出了我，勺子伸回盆里又添了半勺汤：‘今天这个不辣，多喝两口。’",
        "张阿姨收餐盘时看我碗里剩着青椒，把勺子一放：‘下次不吃就说少打点，粮食又不是刮来的。’",
        "我端着餐盘经过窗口，张阿姨举着大勺喊：‘那个谁，汤还没打呢，跑什么跑！’我只好又排回去。",
    ),
    ("食堂阿姨", "help_out"): (
        "张阿姨看我端着汤找不着座，顺手把窗口旁的小板凳踢过来：‘凑合坐，别端着到处晃。’",
        "我忘带饭卡，张阿姨看了眼我身后长长的队，先在小本上记了一笔：‘明天记得来补，别让我去堵你。’",
        "我赶着上课，餐盘里的汤还剩半碗，张阿姨摆摆手：‘去去去，这个我收，下回别剩。’",
    ),
    ("宿管", "chat"): (
        "宿管李阿姨在楼层群发了张我们门口堆鞋的照片，特意圈出我的拖鞋：‘再往走廊摆就给你收走。’",
        "我抱着快递上楼，宿管阿姨从值班室探出头：‘箱子拆了再拿进去，别又堆一地。’",
        "宿管阿姨拿手电照了一圈，把挂在消防栓上的雨伞拎下来：‘这是谁的本事？真着了火你先撑伞是吧。’",
    ),
}

_COLLEGE_PEERS = {"同桌", "死党", "班长", "隔壁班同学"}
# 大学是另一套生活，不用高中课堂段子去凑数。key=(role或__peer__, 互动key)。
_COLLEGE_TEXTS: Dict[Tuple[str, str], Tuple[str, ...]] = {
    ("__peer__", "chat"): (
        "{n}把手机转过来，社团招新的群里正刷屏抢免费盆栽，我俩盯了半天，最后都只是为了那盆绿萝。",
        "我和{n}在食堂新窗口前探头看菜单，前面的人端着酸菜鱼经过，我俩对视一眼，默默换了队。",
        "{n}发来一张猫趴在快递盒里的照片，配文：‘它比我忙。’我回了个白眼，把手机往枕头边一扔，决定再赖十分钟。",
        "{n}非要算这周哪天最不适合上早八，拿手机排了半天，最后得出结论：‘每一天。’我把枕头砸了过去。",
        "我和{n}原本约好去图书馆，结果先在新开的饮品窗口坐了一小时，书连包都没拆。",
        "{n}在宿舍试新买的卷发棒，问我像不像步惊云，我憋着笑说像刚被雷劈过，她举着卷发棒追了我半圈。",
    ),
    ("__peer__", "lend_money"): (
        "{n}看我点外卖凑不够起送价，直接转了二十：‘先点，回头请我喝奶茶就行。’",
        "社团聚餐AA我还差二十，{n}替我先垫上：‘没事，下次你抢着付。’我嘴上答应，心里已经开始装死。",
        "我在小卖部结账时发现校园卡余额不够，{n}把自己的卡往感应区一拍：‘先刷我的，回头请我喝奶茶就行。’",
    ),
    ("__peer__", "betrayed"): (
        "小组作业我熬夜做的部分，{n}上台汇报时连我名字都没带，还说那页错的数据是‘大家一起讨论的结果’。",
        "我吐槽选修课老师点名，转头{n}就把截图发给了课代表，虽然是开玩笑，我还是生了半天闷气。",
        "宿舍约好一起早起，我闹钟响了{n}说再眯五分钟，结果我先被老师点到，{g}在后排精神抖擞地冲我招手。",
    ),
}
# 朋辈里有些事只有晚上/周末在线下发生，不沿用校内版本。
_HOME_PEER_TEXTS: Dict[str, Tuple[str, ...]] = {
    "betrayed": (
        "我私聊跟{n}说这次八成要完蛋，转头聊天截图就出现在小群里，虽然{g}说是手滑，我还是把对话框关了。",
        "我和{n}约好周末一起出门，临时去不了，刚发消息解释完，就看见{g}在群里说‘人家现在可难约了’。",
        "我把攒了半天的心里话发给{n}，晚上在别人的转发里看见了自己的原话，气笑了，回了个句号。",
    ),
}

_COLLEGE_USER_TEXTS: Dict[str, Tuple[str, ...]] = {
    "user_comfort": (
        "熬夜写东西没写完，{n}听我念了半天废话，只回了一句：‘先睡，地球明早再转。’我把电脑合上，嘴上还硬：‘就再关十分钟。’",
        "我说今天什么都没干成，{n}回：‘没断电没饿着，算大捷。’我盯着屏幕笑了下，把堆桌角的外卖盒收了。",
        "{n}让我别跟一门选修课死磕，我回了个‘再挣扎一下’，发完自己先笑了，把笔记翻到了下一页。",
    ),
}

def _dialogue_for(npc: NPCState, inter: Dict[str, Any], *,
                 at_home: bool = False, stage: str = "senior") -> Tuple[str, ...]:
    key = str(inter["key"])
    role = npc.role
    if stage == "college" and role == ROLE_USER:
        special = _COLLEGE_USER_TEXTS.get(key)
        if special:
            return special
    if at_home and role != "妈妈":
        # 在家/假期里朋辈优先用隔着手机的文案，不能落进食堂/宿舍段子；
        # 妈妈继续走下面 _ROLE_TEXTS 里「在家」口吻的专属台词。
        if inter.get("home_texts"):
            return tuple(inter["home_texts"])
        if role in _COLLEGE_PEERS and key in _HOME_PEER_TEXTS:
            return _HOME_PEER_TEXTS[key]
    if stage == "college" and role in _COLLEGE_PEERS:
        special = _COLLEGE_TEXTS.get(("__peer__", key))
        if special:
            return special
    special = _ROLE_TEXTS.get((role, key))
    if special:
        return special
    if at_home and inter.get("home_texts"):
        return tuple(inter["home_texts"])
    if at_home and role in _COLLEGE_PEERS and key in _HOME_PEER_TEXTS:
        return _HOME_PEER_TEXTS[key]
    return tuple(inter.get("texts", ("{n}过来搭了句话",)))

# ---------------------------------------------------------------- 小工具

def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return lo
    if v != v:
        return lo
    return max(lo, min(hi, v))


def _now_dt(state: WorldState) -> datetime:
    stamp = str(getattr(getattr(state, "meta", None), "last_tick", "") or "")
    if stamp:
        try:
            return datetime.fromisoformat(stamp)
        except ValueError:
            pass
    return datetime.now().replace(microsecond=0)


def _find(state: WorldState, npc_id: str) -> Optional[NPCState]:
    for npc in getattr(state, "npcs", []) or []:
        if npc.id == npc_id:
            return npc
    return None


def closeness_cap(npc: NPCState) -> float:
    """这一条关系能长到多亲近。

    女同学可以很亲近，男同学只到「点头之交」——主角是女生，这一档必须硬。
    「用户」单独一档（最亲近、但不封顶得比女同学低）。
    性别未知（老存档）按女同学算，不做无理由的降级。
    """
    if is_user_npc(npc):
        return CLOSENESS_CAP_USER
    if normalize_gender(getattr(npc, "gender", "")) == GENDER_MALE:
        return CLOSENESS_CAP_MALE
    return CLOSENESS_CAP_FEMALE


def cap_closeness(npc: NPCState, value: float) -> float:
    """夹到 [0, 该关系自己的上限]。所有改亲近度的地方都要过这一道。"""
    return min(closeness_cap(npc), _clamp(value))


def _gender_weight(npc: NPCState) -> float:
    """挑人时的性别权重：男同学只做普通同学，被抽到的概率显著低。"""
    if is_user_npc(npc):
        return 1.0
    return GENDER_PICK_WEIGHT.get(normalize_gender(getattr(npc, "gender", "")), 0.8)


def _parse_dt(text: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def _last_mark(npc: NPCState, prefix: str) -> Optional[datetime]:
    latest: Optional[datetime] = None
    for note in list(getattr(npc, "memory", []) or []):
        note = str(note)
        if not note.startswith(prefix) or "@" not in note:
            continue
        dt = _parse_dt(note.split("@", 1)[1])
        if dt is not None and (latest is None or dt > latest):
            latest = dt
    return latest


def _cooldown_ok(state: WorldState, npc: NPCState, prefix: str, hours: float) -> bool:
    """距上次同类变化是否已过冷却。"""
    last = _last_mark(npc, prefix)
    if last is None:
        return True
    return (_now_dt(state) - last) >= timedelta(hours=hours)


def _touch(state: WorldState, npc: NPCState, note: str, limit: int = 8) -> None:
    """写关系流水。

    刻意**不用** `NPCState.touch()`：它内部调 `models.now_iso()` 写的是墙钟时间，
    两次独立进程推演同一 seed 会得到不同的 `last_interact`，直接破坏
    「同 seed 状态 JSON 逐字节一致」这条验收。这里统一用仿真时刻。
    """
    if note:
        npc.memory.append(note)
        if len(npc.memory) > limit:
            del npc.memory[: len(npc.memory) - limit]
    npc.last_interact = _now_dt(state).replace(microsecond=0).isoformat()


def _mk(state: WorldState, kind: str, text: str, valence: float,
        tags: Sequence[str], meta: Dict[str, Any], npc: Optional[NPCState],
        weight: float = 1.0, slot: str = "relation") -> LifeEvent:
    return LifeEvent(
        at=_now_dt(state).replace(microsecond=0).isoformat(),
        slot=slot, kind=kind,
        actors=[npc.name] if npc is not None else [],
        valence=_clamp(valence, -1.0, 1.0), text=text,
        tags=list(tags), meta=dict(meta), weight=float(weight),
    )


# ---------------------------------------------------------------- 名单

def _npc_from_spec(spec: Dict[str, Any], r: random.Random) -> NPCState:
    """按模板建一条关系。名字、性别、初始四维都在模板里。"""
    names = tuple(spec.get("names") or ("同学",))
    npc = NPCState(
        id=str(spec["id"]), name=str(names[r.randrange(len(names))]),
        role=str(spec["role"]),
        gender=normalize_gender(spec.get("gender")),
        closeness=0.0,
        debt=_clamp(spec.get("debt", 0.0)),
        grudge=_clamp(spec.get("grudge", 0.0)),
        favor=_clamp(spec.get("favor", 0.0)),
        conflict_level=0,
    )
    # 初始亲近度也得过性别上限：男同学开局就不该是「很亲」的样子
    npc.closeness = cap_closeness(npc, _clamp(spec.get("closeness", 0.40)))
    return npc


def _mk_user_npc() -> NPCState:
    """「用户」这一条：id 固定 user，永远最亲近，也永远不闹僵。"""
    spec = USER_SPEC
    return NPCState(
        id=USER_NPC_ID, name=str(spec["names"][0]), role=str(spec["role"]),
        gender=normalize_gender(spec.get("gender")),
        closeness=_clamp(spec.get("closeness", 0.92)),
        debt=_clamp(spec.get("debt", 0.0)),
        grudge=_clamp(spec.get("grudge", 0.0)),
        favor=_clamp(spec.get("favor", 0.30)),
        conflict_level=0,
    )


def ensure_roster(state: WorldState, seed: int) -> None:
    """首次生成 NPC 名单；已有名单就只补缺失的人，不重排、不重置数值。

    「用户」条目单独处理：它不是名单里抽出来的第 6~8 个人，而是**每一个存档都要有**
    的那一条。所以哪怕名单已经齐了，缺用户也会补上（老存档升级路径靠这一条）。
    放在列表最前面：关系列表里最亲近的人排第一。
    """
    existing = set()
    for npc in getattr(state, "npcs", []) or []:
        existing.add(npc.id)

    mandatory = _ROSTER_SPEC[:5]
    complete = all(spec["id"] in existing for spec in mandatory) and len(existing) >= 6
    if not complete:
        r = rng_for(int(seed), "roster")
        # 宿管只在住宿档出现：走读生名单里凭空多一个「宿管」，
        # 等于替她安排了她根本没住过的宿舍。
        boarding = clock.is_boarding(getattr(state.meta, "difficulty", ""))
        optional = [s for s in _ROSTER_SPEC[5:]
                    if not s.get("boarding_only") or boarding]
        r.shuffle(optional)
        extra = 1 + r.randrange(len(optional))       # 1..3 个，合计 6..8 人
        picks = list(mandatory) + optional[:extra]

        for spec in picks:
            if spec["id"] in existing:
                continue
            npc = _npc_from_spec(spec, r)
            state.npcs.append(npc)
            existing.add(npc.id)

    if USER_NPC_ID not in existing:
        state.npcs.insert(0, _mk_user_npc())


# ---------------------------------------------------------------- 时段抽样

def maybe_event(state: WorldState, slot: Any, subject: Optional[str],
                r: Optional[random.Random] = None, *,
                at_home: bool = False, stage: str = "senior",
                holiday: bool = False) -> List[LifeEvent]:
    """抽样一条人际互动。只改关系与 needs，不做 IO。

    at_home：这一格她不在学校（放学后在家 / 周末）。选文案时要避开
    「推过来」「替我值日」「下课去小卖部」这类只在学校成立的写法。
    """
    seed = int(getattr(getattr(state, "meta", None), "seed", 0) or 0)
    ensure_roster(state, seed)
    if r is None:
        r = rng_for(seed, "relations", str(getattr(slot, "id", "")))

    kind = str(getattr(slot, "kind", "") or "")
    p = SLOT_CHANCE.get(kind, 0.06)
    if p <= 0 or not chance(r, p):
        return []
    if not state.npcs:
        return []

    npc = _pick_npc(state, kind, r, at_home=at_home, stage=stage, holiday=holiday)
    if npc is None:
        return []
    inter = _pick_interaction(npc, r, state=state, stage=stage)
    if inter is None:
        return []

    events = [_apply_interaction(state, npc, inter, r, at_home=at_home,
                                slot_id=str(getattr(slot, "id", "")), stage=stage)]
    # 负面互动 + 记恨已高 → 冲突升级（带冷却）
    if (inter["key"] in _NEGATIVE_KEYS and npc.grudge >= ESCALATE_GRUDGE
            and npc.conflict_level < 3
            and _cooldown_ok(state, npc, MARK_CONFLICT, ESCALATE_COOLDOWN_H)):
        events.append(escalate(state, npc.id, r))
    # 正面互动 + 正在闹矛盾 → 有机会给个台阶（和解）
    elif (inter["valence"] > 0 and npc.conflict_level > 0
          and _cooldown_ok(state, npc, MARK_RECONCILE, RECONCILE_COOLDOWN_H)):
        if chance(r, _clamp(0.30 + 0.25 * npc.closeness)):
            events.append(reconcile(state, npc.id, r))
    return events


def _pick_npc(state: WorldState, slot_kind: str, r: random.Random, *,
              at_home: bool = False, stage: str = "senior",
              holiday: bool = False) -> Optional[NPCState]:
    affin = set(_ROLE_AFFINITY.get(slot_kind, ()))
    peers = {"同桌", "死党", "隔壁班同学"}
    if at_home:
        # 放学/周末可以线上找同学、和妈妈说话；班主任和食堂阿姨不跟着回家。
        # 长假里多一个低频微信的班长，家里人权重也提上来。
        extra_peers = {"班长"} if holiday else set()
        allowed = (affin | peers | extra_peers | {"妈妈", ROLE_USER}) - {"班主任", "食堂阿姨", "宿管"}
    else:
        # 只抽这一时段真可能同框的人，不再让权重把无关角色全放进池子。
        allowed = (affin | ({"同桌"} if slot_kind == "rest" else set())) - {"妈妈", ROLE_USER}
    if stage == "college":
        # 大学不把班主任/家长查成绩那套搬进宿舍；朋辈和聊天对象仍在。
        allowed &= (peers | {"同桌", "班长", ROLE_USER})
        if at_home:
            allowed.add("妈妈")
    pairs: List[Tuple[NPCState, float]] = []
    for npc in state.npcs:
        if npc.role not in allowed:
            continue
        w = 0.25 + _clamp(npc.closeness)
        if npc.role in affin:
            w += 1.1
        if at_home and holiday:
            if npc.role == "妈妈":
                w += 1.1     # 假期家里人就在家，妈妈不是稀有角色
            elif npc.role in peers or npc.role == "班长":
                w *= 0.60    # 同学以低频微信为主，不挤满假期家里的白天
        if npc.conflict_level >= 3:
            w *= 0.25        # 摊牌之后基本不来往
        elif npc.conflict_level == 2:
            w *= 0.45
        # 性别加权：主角是女生，日常能说上话的多是女同学；男同学只做点头之交
        w *= _gender_weight(npc)
        pairs.append((npc, w))
    if not pairs:
        return None
    return weighted(r, pairs)


def _pick_interaction(npc: NPCState, r: random.Random,
                       state: Optional[WorldState] = None, *, stage: str = "senior") -> Optional[Dict[str, Any]]:
    pairs: List[Tuple[Dict[str, Any], float]] = []
    for item in _ALL_INTERACTIONS:
        roles = item.get("roles")
        if roles is not None and npc.role not in roles:
            continue
        # 大学里没人拿月考排名来管你；同乡/室友的拌嘴仍有，但不套高中家校打分口吻。
        if stage == "college" and item["key"] in ("compared", "asked_score", "borrow_homework", "help_out"):
            continue
        if stage == "college" and npc.role == ROLE_USER and item["key"] == "user_ask_score":
            continue
        w = float(item.get("w", 1.0))
        # 记恨高的人更容易被比较/出卖；亲近的人更容易互相帮忙
        if item["key"] in _NEGATIVE_KEYS:
            w *= 1.0 + 1.5 * npc.grudge
        if item["key"] in ("help_out", "borrow_homework", "chat"):
            w *= 0.6 + 1.2 * npc.closeness
        if state is not None:
            w *= game_flavor.trait_weight(state, npc, item["key"] in _NEGATIVE_KEYS)
        pairs.append((item, w))
    if not pairs:
        return None
    return weighted(r, pairs)


def _apply_interaction(state: WorldState, npc: NPCState, inter: Dict[str, Any],
                       r: random.Random, *, at_home: bool = False,
                       slot_id: str = "relation", stage: str = "senior") -> LifeEvent:
    n = state.needs
    texts = _dialogue_for(npc, inter, at_home=at_home, stage=stage)
    # {g} = 这个人的第三人称：同桌/死党现在是女生，写死「他」会当场出错人。
    # 同一句就算换了数值也还是复读：记住最近说过的原话，先挑新鲜的。
    evo = getattr(state, "evolution", None)
    history: List[str] = []
    if isinstance(evo, dict):
        stored = evo.get("_social_line_history")
        if isinstance(stored, list):
            history = [str(x) for x in stored if isinstance(x, str)]
    rendered = [t.format(n=npc.name, g=pronoun_of(npc.gender, "")) for t in texts]
    fresh = [line for line in rendered if line not in history[-30:]]
    text = (fresh or rendered)[r.randrange(len(fresh or rendered))]
    parent_style: Optional[Dict[str, Any]] = None
    if at_home and npc.role == "妈妈":
        line = game_flavor.parent_line(state, inter["key"], r)
        if line:
            flavored = "%s：%s" % (npc.name, line)
            if flavored not in history[-30:]:
                text = flavored
                parent_style = game_flavor.parent_style(state)
    if isinstance(evo, dict):
        history.append(text)
        evo["_social_line_history"] = history[-60:]

    npc.debt = _clamp(npc.debt + float(inter.get("debt", 0.0)))
    npc.closeness = cap_closeness(npc, npc.closeness + float(inter.get("closeness", 0.0)))
    npc.grudge = _clamp(npc.grudge + float(inter.get("grudge", 0.0)))
    npc.favor = _clamp(npc.favor + float(inter.get("favor", 0.0)))
    if inter.get("money"):
        n.money = round(max(0.0, float(n.money) + float(inter["money"])), 2)
    if inter.get("stress"):
        n.stress = _clamp(n.stress + float(inter["stress"]))
    if inter.get("mood"):
        n.mood = _clamp(n.mood + float(inter["mood"]))
    valence = float(inter.get("valence", 0.0))
    n.mood = _clamp(n.mood + valence * 0.05)

    _touch(state, npc, "%s@%s" % (inter["key"], _now_dt(state).isoformat()))
    meta = {"npc": npc.id, "role": npc.role, "gender": npc.gender,
            "interaction": inter["key"],
            "debt": round(npc.debt, 3), "conflict_level": npc.conflict_level}
    trait = game_flavor.trait_of(state, npc)
    if trait.get("name"):
        meta["trait"] = trait["name"]
    if parent_style is not None:
        meta["parent_style"] = parent_style["name"]
    if at_home:
        meta["home"] = True
    return _mk(state, "人际", text, valence,
               ["人际", inter["key"]], meta,
               npc, weight=1.0 if abs(valence) < 0.4 else 1.4, slot=slot_id)


# ---------------------------------------------------------------- 升级 / 和解

def escalate(state: WorldState, npc_id: str, r: Optional[random.Random] = None) -> LifeEvent:
    """冲突升级一级（0 平和 → 1 别扭 → 2 冷战 → 3 摊牌）。

    触发条件：冲突等级 < 3；冷却（6 小时）已过。
    到顶或冷却中不报错，返回一条说明现状的事件（meta 里标 `blocked`）。
    """
    npc = _find(state, npc_id)
    if npc is None:
        return _mk(state, "人际", "想不起这个人是谁了", 0.0,
                   ["人际", "关系"], {"npc": npc_id, "blocked": "unknown_npc"}, None, 0.4)
    if npc.conflict_level >= 3:
        return _mk(state, "人际", "跟%s还是那副僵样子，谁也没先低头" % npc.name, -0.30,
                   ["人际", "关系", "冲突"],
                   {"npc": npc.id, "conflict_level": 3, "blocked": "max_level"}, npc, 0.8)
    if not _cooldown_ok(state, npc, MARK_CONFLICT, ESCALATE_COOLDOWN_H):
        return _mk(state, "人际", "心里还堵着一口气，没到说话的时候", -0.15,
                   ["人际", "关系"],
                   {"npc": npc.id, "conflict_level": npc.conflict_level,
                    "blocked": "cooldown"}, npc, 0.6)

    npc.conflict_level = min(3, int(npc.conflict_level) + 1)
    npc.grudge = _clamp(npc.grudge + 0.08)
    npc.closeness = cap_closeness(npc, npc.closeness - 0.07)
    npc.favor = _clamp(npc.favor - 0.05)
    state.needs.mood = _clamp(state.needs.mood - 0.06)
    state.needs.stress = _clamp(state.needs.stress + 0.05)
    _touch(state, npc, "%s%s" % (MARK_CONFLICT, _now_dt(state).isoformat()))

    tpl, valence = _LEVEL_TEXT[npc.conflict_level]
    return _mk(state, "人际", tpl.format(n=npc.name), valence,
               ["人际", "关系", "冲突"],
               {"npc": npc.id, "conflict_level": npc.conflict_level,
                "grudge": round(npc.grudge, 3)}, npc, 1.5)


def reconcile(state: WorldState, npc_id: str, r: Optional[random.Random] = None) -> LifeEvent:
    """和解：冲突等级降一级。成功率看亲近/偏爱/人情债，记恨会拖后腿。

    触发条件：冲突等级 > 0；冷却（12 小时）已过。失败也会进冷却（试过没成）。
    """
    seed = int(getattr(getattr(state, "meta", None), "seed", 0) or 0)
    if r is None:
        r = rng_for(seed, "reconcile", npc_id, _now_dt(state).isoformat())

    npc = _find(state, npc_id)
    if npc is None:
        return _mk(state, "人际", "想不起这个人是谁了", 0.0,
                   ["人际", "关系"], {"npc": npc_id, "blocked": "unknown_npc"}, None, 0.4)
    if npc.conflict_level <= 0:
        return _mk(state, "人际", "跟%s本来也没闹僵" % npc.name, 0.05,
                   ["人际", "关系"],
                   {"npc": npc.id, "conflict_level": 0, "blocked": "no_conflict"}, npc, 0.4)
    if not _cooldown_ok(state, npc, MARK_RECONCILE, RECONCILE_COOLDOWN_H):
        return _mk(state, "人际", "还在冷战，谁也没先开口", -0.05,
                   ["人际", "关系"],
                   {"npc": npc.id, "conflict_level": npc.conflict_level,
                    "blocked": "cooldown"}, npc, 0.6)

    prob = _clamp(0.30 + 0.40 * npc.closeness + 0.25 * npc.favor
                  + 0.20 * npc.debt - 0.55 * npc.grudge)
    if not chance(r, prob):
        npc.grudge = _clamp(npc.grudge + 0.02)
        _touch(state, npc, "%s%s" % (MARK_RECONCILE, _now_dt(state).isoformat()))
        return _mk(state, "人际", "想跟%s搭句话，对方没接住" % npc.name, -0.10,
                   ["人际", "关系"],
                   {"npc": npc.id, "conflict_level": npc.conflict_level,
                    "blocked": "failed", "prob": round(prob, 3)}, npc, 0.8)

    npc.conflict_level = max(0, int(npc.conflict_level) - 1)
    npc.grudge = _clamp(npc.grudge - 0.12)
    npc.closeness = cap_closeness(npc, npc.closeness + 0.05)
    npc.favor = _clamp(npc.favor + 0.02)
    state.needs.mood = _clamp(state.needs.mood + 0.05)
    state.needs.stress = _clamp(state.needs.stress - 0.04)
    _touch(state, npc, "%s%s" % (MARK_RECONCILE, _now_dt(state).isoformat()))
    return _mk(state, "人际", "跟%s把话说明白了，冷战算是过去了" % npc.name, 0.42,
               ["人际", "关系", "和解"],
               {"npc": npc.id, "conflict_level": npc.conflict_level,
                "grudge": round(npc.grudge, 3)}, npc, 1.4)


# ---------------------------------------------------------------- 用户
#
# 「用户」是关系网里的一条，不是旁白里的一个词：有四维、能被事件改、
# 会出现在 WebUI 的关系列表里。下面三个函数是给别的模块用的接口。

#: 考完试跟用户汇报的三种口气（退步 / 进步 / 持平）
_EXAM_TALK: Dict[str, Tuple[str, ...]] = {
    "down": ("跟{n}说了这次月考退步，说完心里反倒松一点",
             "把成绩发给{n}，又补了一句「别安慰我」"),
    "up": ("跟{n}报了这次的进步，尾音都翘起来",
           "第一个想到要告诉的人是{n}"),
    "flat": ("跟{n}说这次跟上次差不多，没什么好讲的",),
}


def user_npc(state: WorldState) -> Optional[NPCState]:
    """拿到「用户」那一条；老存档里没有就现建一条（幂等）。"""
    user = _find(state, USER_NPC_ID)
    if user is not None:
        return user
    ensure_roster(state, int(getattr(getattr(state, "meta", None), "seed", 0) or 0))
    return _find(state, USER_NPC_ID)


def user_event(state: WorldState, key: str = "user_praise",
               r: Optional[random.Random] = None) -> List[LifeEvent]:
    """让用户主动做一件事：夸她一句、问她今天怎么样。

    key 取 _USER_INTERACTIONS 里的键，认不出来就退回第一条（说话）。
    别的模块（制度奖励、用户点了按钮）可以直接调它，走的是同一套四维更新。
    """
    user = user_npc(state)
    if user is None:
        return []
    inter = next((i for i in _USER_INTERACTIONS if i["key"] == str(key)), None)
    if inter is None:
        inter = _USER_INTERACTIONS[0]
    if r is None:
        seed = int(getattr(getattr(state, "meta", None), "seed", 0) or 0)
        r = rng_for(seed, "user", str(inter["key"]), _now_dt(state).isoformat())
    return [_apply_interaction(state, user, inter, r)]


def exam_talk(state: WorldState, exam: Any = None,
              r: Optional[random.Random] = None) -> List[LifeEvent]:
    """考完试会跟用户说一句（考砸了尤其会说）。

    这是「她考砸了会和用户说」的落点：由 sim/rules.py 在成绩结算后调用，
    效果与普通互动一致——写进用户的 memory、改亲近/偏爱、改我的心情。
    已结算过的同一场考试只汇报一次（靠 memory 里的「考试汇报@<at>」去重）。
    """
    user = user_npc(state)
    if user is None:
        return []
    if exam is None:
        exams = list(getattr(state, "exams", None) or [])
        exam = exams[-1] if exams else None
    if exam is None:
        return []

    mark = "考试汇报@%s" % str(getattr(exam, "at", "") or "")
    if any(str(note) == mark for note in list(user.memory or [])):
        return []                                  # 同一场考试只汇报一次

    delta = int(getattr(exam, "rank_delta", 0) or 0)
    key = "up" if delta > 0 else ("down" if delta < 0 else "flat")

    if r is None:
        seed = int(getattr(getattr(state, "meta", None), "seed", 0) or 0)
        r = rng_for(seed, "exam_talk", str(getattr(exam, "at", "")))
    text = _EXAM_TALK[key][r.randrange(len(_EXAM_TALK[key]))].format(n=user.name)

    valence = {"up": 0.34, "down": -0.16, "flat": 0.02}[key]
    user.closeness = cap_closeness(user, user.closeness + 0.01)
    user.favor = _clamp(user.favor + (0.01 if key == "up" else 0.0))
    needs = getattr(state, "needs", None)
    if needs is not None:
        needs.mood = _clamp(needs.mood + (0.03 if key == "up" else (-0.01 if key == "down" else 0.0)))
        if key == "down":
            needs.stress = _clamp(needs.stress - 0.02)   # 说出来能松一点
    _touch(state, user, mark, limit=8)
    return [_mk(state, "人际", text, valence,
                ["人际", "用户", "月考", key],
                {"npc": user.id, "role": user.role, "gender": user.gender,
                 "interaction": "exam_talk", "exam": str(getattr(exam, "name", "")),
                 "rank": int(getattr(exam, "rank", 0) or 0),
                 "rank_delta": delta, "closeness": round(user.closeness, 3)},
                user, 1.25)]


def relation_snapshot(state: WorldState) -> List[Dict[str, Any]]:
    """关系列表快照（WebUI 与别的模块共用）：谁的、什么关系、性别、四维。"""
    ensure_roster(state, int(getattr(getattr(state, "meta", None), "seed", 0) or 0))
    out: List[Dict[str, Any]] = []
    for npc in list(getattr(state, "npcs", None) or []):
        trait = game_flavor.trait_of(state, npc)
        out.append({
            "id": npc.id, "name": npc.name, "role": npc.role,
            "gender": npc.gender, "is_user": is_user_npc(npc),
            "pronoun": pronoun_of(npc.gender, self_pronoun_default(npc)),
            "closeness": round(float(npc.closeness), 3),
            "debt": round(float(npc.debt), 3),
            "grudge": round(float(npc.grudge), 3),
            "favor": round(float(npc.favor), 3),
            "conflict_level": int(npc.conflict_level),
            "closeness_cap": round(closeness_cap(npc), 3),
            "last_interact": npc.last_interact,
            "trait": trait.get("name", ""),
            "trait_note": trait.get("desc", ""),
        })
    return out


def self_pronoun_default(npc: NPCState) -> str:
    """性别不明时的称呼：用户用「你」，其余按名字说话（不带「他」）。"""
    return "你" if is_user_npc(npc) else ""


# ---------------------------------------------------------------- 日结漂移

def daily_drift(state: WorldState, r: random.Random) -> None:
    """关系网每天漂一次：债淡化、记恨发酵、偏爱变淡、冷战可能自然降温。"""
    for npc in getattr(state, "npcs", []) or []:
        npc.debt = _clamp(npc.debt * DEBT_DECAY)          # 人情债随时间淡化
        npc.favor = _clamp(npc.favor * 0.985)             # 偏爱会淡（老师换新人疼）

        level = int(npc.conflict_level)
        if level in GRUDGE_FERMENT:
            npc.grudge = _clamp(npc.grudge + GRUDGE_FERMENT[level])   # 记恨发酵
        else:
            npc.grudge = _clamp(npc.grudge * GRUDGE_DECAY)

        base = _BASE_CLOSENESS.get(npc.role, 0.40)
        base = min(base, closeness_cap(npc))       # 回归目标也得受性别上限管
        npc.closeness = cap_closeness(npc, npc.closeness + (base - npc.closeness) * 0.02)

        # 冷战久了有台阶可下：记恨降到低位 + 距上次升级满一天 → 有概率降一级
        if level > 0 and npc.grudge < 0.30 and chance(r, 0.20) \
                and _cooldown_ok(state, npc, MARK_CONFLICT, 24.0):
            npc.conflict_level = max(0, level - 1)
            _touch(state, npc, "降温@%s" % _now_dt(state).isoformat())


__all__ = [
    "ESCALATE_COOLDOWN_H", "RECONCILE_COOLDOWN_H", "MARK_CONFLICT", "MARK_RECONCILE",
    "CLOSENESS_CAP_FEMALE", "CLOSENESS_CAP_MALE", "CLOSENESS_CAP_USER",
    "GENDER_PICK_WEIGHT", "USER_SPEC",
    "ensure_roster", "maybe_event", "daily_drift", "escalate", "reconcile",
    "user_npc", "user_event", "exam_talk", "relation_snapshot",
    "closeness_cap", "cap_closeness",
]
