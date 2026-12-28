# -*- coding: utf-8 -*-
"""桌面小角落与零食抽屉（B 方案）。

边界先说死：
- 摆件、小垃圾和零食固定放在她的收纳地：大学全日制与中学住宿生放在**宿舍上床下桌**
  （`location == "宿舍"`），中学走读生放在**家里书桌**（`location == "家"`）。
  只有她真在收纳地且醒着（非 sleep/class/study/exam）时，才能摆/换摆件、吃抽屉零食、
  补货或拆你送的包裹；在教室、食堂、路上、校外或大学生放假回家（东西留在宿舍）时一律不碰。
- 钱分两笔：`needs.money` 仍是吃饭/日常开销的饭钱，本模块在 `evolution["stuff_ledger"]`
  里另记零花钱 `pocket`。首次初始化按占比从饭钱里划一笔当零花钱（默认 0.25：800 拆成
  600 饭钱 + 200 零花钱），之后每次 30 天发生活费周期也按占比划入零花钱，总额不凭空变多。
- 买东西优先扣零花钱；零花钱不够可动用一点饭钱（`tight`），但买完后饭钱必须守住
  「距离下次发生活费每天 15 元」的底线（最低 45 元），否则判 `danger` 硬拦：
  只记「她想要但没买」的心愿和趋势，绝不自动扣款下单。
- 零食预绑身体 `food.FOODS` 里实测 `selectable=True` 的英文 key：身体 `log_meal` 对未知
  名称会整包拒收，中文模糊名还可能被解析成别的食材（如水/鸡蛋）。
- 池子构成：基础 26 款通用萌物/文创小物（无外部 IP）+ 39 款「AI 周边小垃圾」
  （12 个社区模型娘形象 + 麦麦吉祥物橘子萨卡班甲鱼，每个角色各出手办/吧唧/亚克力平面挂件 3 种）。
  周边款只存文字外观描述 `appearance`（不打包任何原图），生图时经 `trinket_photo_prompt`
  把外观与材质文字直接作为绘图提示文字递给随拍 planner 的 draw 工具。

本模块纯逻辑，不直接 await 任何 RPC；身体投喂由插件侧执行成功后再调 commit_*。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import hashlib
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from ..core.models import LifeEvent
except ImportError:  # pragma: no cover - 单测以插件目录为根
    from core.models import LifeEvent

__all__ = [
    "LEDGER_KEY", "TRINKETS", "SNACKS", "TRINKET_BY_KEY", "SNACK_BY_KEY",
    "MERCH_ROLES", "trinket_photo_prompt", "recent_photo_trinkets",
    "ledger", "pocket_of", "maintenance", "quote_purchase", "pay_for",
    "is_home_location", "desk_place_kind", "summary_text", "pending_talks", "mark_talked",
    "plan_eat", "commit_eat", "bridge_action",
    "plan_restock", "commit_restock",
    "plan_trinket", "commit_trinket",
    "commit_caution", "due_promises", "commit_promise", "drop_expired",
    "expired_pending", "commit_expired_note", "flush_expired_pending",
    "match_gift_promise", "add_promise",
]

LEDGER_KEY = "stuff_ledger"
DESK_CAP = 5
STASH_CAP = 20
PANTRY_CAP = 12
WANT_CAP = 3
PROMISE_CAP = 5
FRESH_DAYS = 7
DAYS_PER_ALLOWANCE = 30       # 与 core.engine.ALLOWANCE_EVERY_DAYS 一致
ALLOWANCE_GRANT = 1800.0      # 与 core.engine.ALLOWANCE_AMOUNT 一致
FOOD_FLOOR_PER_DAY = 15.0     # 动饭钱买东西时，到下次发生活费每天至少留下的饭钱
MIN_MEAL_GUARD = 45.0         # 饭钱硬底线（再近的发钱日也不能低于它）
SNACK_MIN_GAP_MIN = 120       # 两顿家里零食至少隔两小时


@dataclass(frozen=True)
class Trinket:
    key: str
    name: str
    short: str
    keywords: Tuple[str, ...]
    price: float
    blind: bool = False
    form: str = ""        # ""=普通小物；"手办"/"吧唧"/"亚克力挂件"=AI 周边形态
    appearance: str = ""  # 角色外观文字梗概（纯文字，不打包原图；供生图直接引用）


@dataclass(frozen=True)
class Snack:
    key: str
    name: str
    short: str
    keywords: Tuple[str, ...]
    food_key: str
    kind: str          # snack / drink（对应身体 log_meal 的 kind）
    price: float
    portion: float
    smelly: bool
    shelf_days: int
    unit: str          # 包 / 瓶 / 盒


# 26 个基础小垃圾/摆件：主力 6~15 元，无外部 IP；2 个盲盒盲袋类有小概率非心仪款。
# 注意顺序保持不动：既有测试与存档会用前 26 项下标/key 定位，新周边一律追加在后面。
_BASE_TRINKETS: Tuple[Trinket, ...] = (
    Trinket("capybara_mokugyo", "卡皮巴拉小木鱼摆件", "小木鱼", ("卡皮巴拉", "木鱼"), 9.9),
    Trinket("fortune_mahjong", "发财小麻将牌摆件", "发财小麻将", ("麻将", "发财"), 6.5),
    Trinket("toast_squishy", "慢回弹小吐司捏捏", "吐司捏捏", ("吐司捏捏", "捏捏", "慢回弹"), 12.0),
    Trinket("cake_candle_deco", "草莓蛋糕造型小摆件（装饰蜡烛款）", "草莓小蛋糕摆件", ("草莓蛋糕", "小蜡烛"), 15.0),
    Trinket("cream_clip_box", "奶油胶小发卡收纳盒", "奶油胶小盒子", ("奶油胶", "收纳盒"), 13.9),
    Trinket("plaster_cat", "歪头小石膏猫摆件", "歪头小猫", ("石膏猫", "歪头小猫", "小猫摆件"), 9.9),
    Trinket("succulent_pot", "多肉小盆栽（奶白瓷盆）", "小多肉", ("多肉", "小盆栽"), 12.0),
    Trinket("duck_nightlight", "小鸭子迷你小夜灯", "小鸭夜灯", ("小夜灯", "小鸭灯", "夜灯"), 15.0),
    Trinket("dog_acrylic_stand", "手绘小狗亚克力立牌", "小狗立牌", ("小狗立牌", "亚克力立牌", "立牌"), 8.0),
    Trinket("mini_answer_book", "迷你答案之书小本", "迷你答案书", ("答案之书", "答案书"), 9.0),
    Trinket("sunflower_plush", "小太阳花毛绒挂件（挂书桌挂钩）", "太阳花挂件", ("太阳花", "毛绒挂件"), 10.0),
    Trinket("glow_planet", "夜光小星球玻璃球摆件", "小星球", ("小星球", "玻璃球"), 14.5),
    Trinket("lucky_cat_mini", "迷你招财猫小摆件", "小招财猫", ("招财猫",), 12.8),
    Trinket("fruit_soft_clay_set", "水果软胶小摆件三个装", "水果小摆件", ("软胶摆件", "水果摆件"), 11.0),
    Trinket("desk_gashapon", "迷你桌面小扭蛋机（手拧装饰款）", "小扭蛋机", ("扭蛋机",), 15.0),
    Trinket("stamp_tin_box", "复古小邮票贴纸收纳铁盒", "贴纸小铁盒", ("铁盒", "邮票贴纸"), 7.5),
    Trinket("guka_disc_kit", "咕卡小圆盘材料包", "咕卡材料包", ("咕卡",), 9.9),
    Trinket("washi_tape_mini", "手帐胶带分装小卷（三卷装）", "小手帐胶带", ("手帐胶带", "胶带分装", "胶带"), 12.0),
    Trinket("block_plant", "像素积木小盆栽拼装件", "积木小盆栽", ("积木盆栽", "积木"), 14.9),
    Trinket("cat_chopstick_rest", "陶瓷小猫筷架（摆着当小景）", "陶瓷小猫", ("小猫筷架", "陶瓷小猫"), 8.5),
    Trinket("wish_jar", "星星许愿玻璃小罐", "许愿小玻璃罐", ("许愿瓶", "小玻璃罐"), 10.5),
    Trinket("cloud_magnet", "软糯小云朵磁吸贴", "小云朵磁吸", ("云朵磁吸", "小云朵"), 7.9),
    Trinket("mini_record_coaster", "迷你黑胶唱片造型杯垫", "唱片小杯垫", ("唱片杯垫", "小杯垫"), 9.0),
    Trinket("mushroom_ceramic", "小蘑菇陶瓷摆件", "小蘑菇", ("小蘑菇", "蘑菇摆件"), 11.8),
    Trinket("animal_mini_box", "小动物迷你扭蛋盲盒", "动物盲盒", ("动物盲盒", "扭蛋盲盒"), 12.0, blind=True),
    Trinket("animal_acrylic_bag", "可爱动物亚克力小立牌盲袋", "立牌盲袋", ("立牌盲袋", "盲袋"), 10.0, blind=True),
)

# 20 项零食：food_key 全部离线验证过在 body.food.FOODS 且 selectable=True。
SNACKS: Tuple[Snack, ...] = (
    Snack("milk_bread", "奶香手撕小面包", "小面包", ("手撕面包", "小面包", "面包"), "Bread", "snack", 2.5, 0.6, False, 15, "包"),
    Snack("steam_cake", "港式蒸蛋糕", "蒸蛋糕", ("蒸蛋糕",), "ChiffonCake", "snack", 2.5, 0.4, False, 15, "包"),
    Snack("cake_roll", "奶油蛋糕卷", "蛋糕卷", ("蛋糕卷",), "CakeRoll", "snack", 3.0, 0.5, False, 10, "盒"),
    Snack("choco_cookie", "巧克力夹心饼干", "夹心饼干", ("夹心饼干", "饼干"), "Cookie", "snack", 3.5, 0.5, False, 60, "包"),
    Snack("soda_cracker", "芝士苏打饼干", "苏打饼干", ("苏打饼干",), "SodaCracker", "snack", 2.0, 0.6, False, 90, "包"),
    Snack("cucumber_chips", "黄瓜味薯片", "薯片", ("薯片",), "PotatoChips", "snack", 4.5, 0.5, True, 90, "包"),
    Snack("millet_crisp", "小米锅巴", "锅巴", ("锅巴",), "RiceCrisp", "snack", 3.0, 0.5, True, 90, "包"),
    Snack("latiao_small", "小包辣条", "辣条", ("辣条",), "Latiao", "snack", 1.5, 0.6, True, 90, "包"),
    Snack("beef_jerky", "牛肉干小袋", "牛肉干", ("牛肉干", "肉干"), "MeatJerky", "snack", 6.0, 0.5, False, 90, "袋"),
    Snack("seaweed_crisp", "芝麻海苔脆", "海苔脆", ("海苔",), "Seaweed", "snack", 3.0, 1.0, False, 90, "包"),
    Snack("daily_nuts", "每日坚果小包", "每日坚果", ("每日坚果", "坚果"), "MixedNuts", "snack", 4.0, 0.5, False, 90, "包"),
    Snack("mango_dry", "芒果干小袋", "芒果干", ("芒果干",), "DriedMango", "snack", 4.5, 0.6, False, 60, "袋"),
    Snack("dark_choco", "黑巧克力小块", "巧克力", ("黑巧", "巧克力"), "DarkChocolate", "snack", 4.0, 0.5, False, 120, "板"),
    Snack("jelly_cup", "吸吸果冻", "果冻", ("果冻",), "Jelly", "snack", 2.0, 0.7, False, 90, "袋"),
    Snack("fruit_candy", "什锦水果硬糖", "水果糖", ("水果糖", "硬糖"), "Candy", "snack", 1.5, 1.0, False, 120, "小袋"),
    Snack("nougat", "花生牛轧糖", "牛轧糖", ("牛轧糖",), "Nougat", "snack", 3.0, 0.7, False, 60, "包"),
    Snack("peach_soda", "白桃气泡水", "白桃气泡水", ("气泡水",), "Soda", "drink", 3.5, 0.8, False, 90, "瓶"),
    Snack("iced_tea", "柠檬冰红茶", "冰红茶", ("冰红茶",), "IcedTea", "drink", 3.5, 0.6, False, 90, "瓶"),
    Snack("cola_mini", "可乐（小罐）", "小可乐", ("可乐",), "Coke", "drink", 2.5, 0.6, False, 120, "罐"),
    Snack("probiotic_drink", "乳酸菌小饮料", "乳酸菌饮料", ("乳酸菌",), "Probiotic", "drink", 3.0, 1.0, False, 20, "瓶"),
)

# 39 款 AI 周边小垃圾：12 个模型娘（ZipZipPipe 社区原设外观锚点，纯文字描述）+ 麦麦吉祥物橘子萨卡班甲鱼，
# 每个角色各出「手办 / 吧唧 / 亚克力挂件」3 款（共 13 × 3 = 39 款）。非盲盒，款式所见即所得。
# 元组字段：(角色 slug, 展示短名 base, 名称前缀, 角色专属关键词, 外观文字描述, (手办价, 吧唧价, 亚克力挂件价))
MERCH_ROLES: Tuple[Tuple[str, str, str, Tuple[str, ...], str, Tuple[float, float, float]], ...] = (
    ("gpt", "GPT龙娘", "GPT龙娘（ChatGPT）",
     ("GPT龙娘", "gpt龙娘", "GPT娘", "gpt娘", "ChatGPT娘", "chatgpt娘", "GPT", "gpt"),
     "白发龙娘，头生白色龙角、背后一对白色半透明小翼，身后拖着白色龙尾，穿露肩白金色长裙，腰间有玫瑰形纹章",
     (19.9, 6.9, 11.9)),
    ("claude", "Claude娘", "Claude娘",
     ("Claude娘", "claude娘", "Claude", "claude", "克劳德"),
     "Claude 娘，橘红色长卷发，鬓边别着橙色小花与黑色缎带，穿米白、橘色和深棕拼接的长裙，怀里抱着一本小书",
     (19.9, 6.9, 11.9)),
    ("gemini", "Gemini猫娘", "Gemini猫娘",
     ("Gemini猫娘", "gemini猫娘", "Gemini娘", "gemini娘", "Gemini", "gemini"),
     "Gemini 猫娘，蓝紫渐变长卷发，长着猫耳和猫尾，眼睛一紫一金（异色瞳），穿深蓝色带星星装饰的短裙，身边飘着小彩星",
     (19.9, 6.9, 11.9)),
    ("deepseek", "鲸鱼娘", "DeepSeek鲸鱼娘",
     ("鲸鱼娘", "DeepSeek娘", "deepseek娘", "DeepSeek", "deepseek", "蓝色大肥鱼", "大肥鱼"),
     "DeepSeek 鲸鱼女仆娘（蓝色大肥鱼），蓝色渐变长发，头两侧有小鳍、头顶翘一根呆毛，穿深蓝女仆装配白色围裙（围裙上有小鲸鱼图案），身后拖着一条大鲸鱼尾",
     (19.9, 6.9, 11.9)),
    ("kimi", "Kimi娘", "Kimi娘（月之暗面）",
     ("Kimi娘", "kimi娘", "Kimi", "kimi", "月之暗面娘"),
     "Kimi 月之暗面娘，银白色长卷发，穿深蓝星空披风配黑白女仆长裙，头戴新月形蝴蝶结发饰，腰间挂着带字母 K 的小吊牌",
     (19.9, 6.9, 11.9)),
    ("qwen", "千问大小姐", "千问大小姐（Qwen）",
     ("千问大小姐", "千问娘", "千问", "Qwen娘", "qwen娘", "Qwen", "qwen", "通义千问"),
     "千问大小姐（通义千问娘），蓝紫色长卷发带侧边麻花辫，穿蓝白国风立领长裙，头戴带小花饰的深蓝色小礼帽，手持一柄折扇",
     (20.9, 6.9, 12.9)),
    ("glm", "GLM狐耳娘", "GLM狐耳女仆娘",
     ("GLM狐耳娘", "glm狐耳娘", "GLM娘", "glm娘", "GLM", "glm", "智谱娘"),
     "GLM 狐耳女仆娘，黑色长发，黑色狐耳和白尖黑狐尾，头戴印有字母 Z 的黑色蕾丝睡帽，穿黑白女仆裙",
     (19.9, 6.9, 11.9)),
    ("llama", "Llama羊驼娘", "Llama羊驼娘",
     ("Llama羊驼娘", "llama羊驼娘", "Llama娘", "llama娘", "Llama", "llama", "羊驼娘"),
     "Llama 羊驼娘，奶白色蓬松长卷发，长着毛茸茸的羊驼耳，穿米白色宽松连帽卫衣配白色长裙，胸前挂着无限符号形小挂饰，脚上穿羊驼造型小拖鞋",
     (19.9, 6.9, 11.9)),
    ("doubao", "豆包娘", "豆包娘",
     ("豆包娘", "豆包周边"),  # 故意不放裸「豆包」二字，防止用户说「给你买个豆包吃」误绑成玩偶周边
     "豆包娘，紫色单侧高马尾长发，穿蓝白拼色运动风短裙，胸前挂着小工牌，怀里抱着豆包吉祥物小玩偶，另一只手指尖托着一只蓝色小纸飞机",
     (19.9, 6.9, 11.9)),
    ("ernie", "文心一言娘", "文心一言娘",
     ("文心一言娘", "文心一言", "文心娘", "ERNIE娘", "ernie娘", "ERNIE", "ernie"),
     "文心一言娘，深蓝紫色长发、别着蓝色六边形徽记小发夹，穿白色蕾丝边长裙配蓝色披肩斗篷、胸前系蓝蝴蝶结，白袜配印蓝色标的蓝白拖鞋，坐在轮椅上，轮椅旁立着挂蓝色药液袋的输液架、架旁带小型监护屏幕，怀里抱着一摞贴蓝书签的厚书，脚边地上还堆着几摞厚书和一本摊开的书",
     (19.9, 6.9, 11.9)),
    ("grok", "Grok娘", "Grok娘",
     ("Grok娘", "grok娘", "Grok", "grok"),
     "Grok 娘，金色双马尾长发，穿黑色哥特风长裙配深红裙摆内衬，头戴黑色小恶魔翼发饰，肩上扛着一把黑金配色的 X 形双刃小斧",
     (20.9, 6.9, 12.9)),
    ("minimax", "MiniMax娘", "MiniMax娘",
     ("MiniMax娘", "minimax娘", "MiniMax", "minimax", "海螺娘"),
     "MiniMax 娘，橙粉色短发，头戴白色贝雷帽，穿米白小外套配卡其色格纹裙，手托一枚小海螺，斜挎小包上插着小场记板，腰间挂着迷你录音麦",
     (19.9, 6.9, 11.9)),
    ("orange_fish", "萨卡班甲鱼", "橘子萨卡班甲鱼",
     ("橘子萨卡班甲鱼", "萨卡班甲鱼", "橘子鱼", "麦麦吉祥物", "橘子甲鱼"),
     "橘子萨卡班甲鱼（麦麦吉祥物），橘色圆滚滚的斜切椭圆小鱼，下半截是圆鼓鼓的白色肚皮，两只呆萌圆眼（白眼圈黑瞳仁），嘴是一个小小的黑色三角形，头顶一根绿柄上长着两片亮绿色小叶芽",
     (18.9, 6.5, 10.9)),
)

# 每种周边形态：(form 标签, key 后缀, short 拼接后缀, name 拼接后缀, 价格下标, 交叉关键词后缀)
_MERCH_FORMS: Tuple[Tuple[str, str, str, str, int, Tuple[str, ...]], ...] = (
    ("手办", "figurine", "手办", "Q版手办", 0, ("手办", "的手办", "Q版手办")),
    ("吧唧", "badge", "吧唧", "马口铁吧唧（徽章）", 1, ("吧唧", "的吧唧", "徽章", "的徽章")),
    ("亚克力挂件", "acrylic", "亚克力挂件", "亚克力平面挂件（钥匙扣）", 2,
     ("亚克力挂件", "的亚克力挂件", "亚克力", "的亚克力", "挂件", "的挂件", "钥匙扣", "的钥匙扣")),
)


def _build_merch_trinkets() -> Tuple[Trinket, ...]:
    out: List[Trinket] = []
    for slug, short_base, label, aliases, appearance, prices in MERCH_ROLES:
        for form, fkey, sh_suf, nm_suf, pi, cross_sufs in _MERCH_FORMS:
            short = short_base + sh_suf
            name = label + nm_suf
            # 交叉关键词（如「千问的吧唧」「鲸鱼娘手办」「萨卡班甲鱼的挂件」）比裸角色名更长，
            # 送礼匹配按最长词优先，确保说「千问的吧唧」时命中吧唧而不是排在前面的手办。
            kws: List[str] = list(aliases)
            for a in aliases:
                for s in cross_sufs:
                    w = a + s
                    if w not in kws:
                        kws.append(w)
            out.append(Trinket(
                "merch_%s_%s" % (slug, fkey), name, short, tuple(kws),
                float(prices[pi]), False, form, appearance,
            ))
    return tuple(out)


TRINKETS: Tuple[Trinket, ...] = _BASE_TRINKETS + _build_merch_trinkets()

TRINKET_BY_KEY: Dict[str, Trinket] = {t.key: t for t in TRINKETS}
SNACK_BY_KEY: Dict[str, Snack] = {s.key: s for s in SNACKS}


def trinket_photo_prompt(item: Any) -> str:
    """把一件摆件/周边转成可直接给绘图模型（draw prompt）使用的纯文字外观与材质描述。

    只依赖内置 `appearance` 文字描述，不引用也不打包任何图片文件。
    """
    spec = TRINKET_BY_KEY.get(item) if isinstance(item, str) else item
    if spec is None:
        return ""
    look = str(getattr(spec, "appearance", "") or getattr(spec, "name", "") or "").strip()
    if not look:
        return ""
    form = str(getattr(spec, "form", "") or "").strip()
    if form == "吧唧":
        return ("一枚直径58mm的圆形马口铁吧唧徽章特写，金属包边与微反光镀层质感，摆在书桌角的小展示架上，"
                "吧唧上的Q版柄图是：%s。柔和室内自然光，近景特写清晰，背景虚化，无水印或多余文字标签" % look)
    if form == "亚克力挂件":
        return ("一枚双面夹层亚克力平面挂件（钥匙扣）特写，配银色小珠链，透明亚克力边缘按图案轮廓切割、微微透光反光，"
                "挂在书桌台灯边或小挂钩上，亚克力里印的Q版图案是：%s。自然光下通透有质感，近景特写，背景虚化，无水印或多余文字标签" % look)
    return ("桌面一角的小手办特写：%s。Q版PVC涂装小手办，造型圆润可爱、做工精致，立在圆形小底座上摆在木质书桌角，"
            "柔和自然光，近景清晰，背景虚化，无水印或多余文字标签" % look)


def recent_photo_trinkets(state: Any, now: datetime,
                          max_age_min: float = 60.0) -> List[Dict[str, Any]]:
    """返回最近刚摆上书桌、带 `photo_trinket` 标记的周边事件（新在前），供随拍挑画面使用。

    只从 `state.recent` 读（不自行生成事件），默认 60 分钟内有效：她刚摆上书桌就想拍，
    放太久翻篇后不硬凑一张随拍。
    """
    out: List[Dict[str, Any]] = []
    try:
        rows = list(getattr(state, "recent", None) or [])
        now_ts = now.timestamp()
    except Exception:  # noqa: BLE001
        return out
    for row in reversed(rows):
        if not isinstance(row, dict):
            continue
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        tkey = str(meta.get("photo_trinket") or "").strip()
        if not tkey or tkey not in TRINKET_BY_KEY:
            continue
        text = str(row.get("text") or "").strip()
        at_s = str(row.get("at") or "").strip()
        try:
            at_ts = datetime.fromisoformat(at_s).timestamp()
            age_min = (now_ts - at_ts) / 60.0
        except (TypeError, ValueError, OverflowError):
            continue
        if age_min > max_age_min or age_min < -5.0:
            continue
        out.append({"key": tkey, "text": text or str(TRINKET_BY_KEY[tkey].short),
                    "at": at_s, "talk_id": str(meta.get("stuff_talk_id") or "")})
    return out


# ---------------------------------------------------------------- 小工具

def _evo(state: Any) -> Optional[Dict[str, Any]]:
    evo = getattr(state, "evolution", None)
    return evo if isinstance(evo, dict) else None


def ledger(state: Any, create: bool = True) -> Optional[Dict[str, Any]]:
    evo = _evo(state)
    if evo is None:
        return None
    box = evo.get(LEDGER_KEY)
    if not isinstance(box, dict):
        if not create:
            return None
        box = {
            "version": 1,
            "split_done": False,
            "pocket": 0.0,
            "last_pocket_topup_day": 0,
            "desk": [],
            "stash": [],
            "pantry": [],
            "wants": [],
            "promises": [],
            "talk": [],
            "expired_pending": [],
            "last_expire_day": "",
            "last_gift_fps": {},
            "last_caution_day": "",
            "seq": 0,
            "stats": {},
        }
        evo[LEDGER_KEY] = box
    _normalize_box(box)
    return box


def _normalize_box(box: Dict[str, Any]) -> None:
    for key in ("desk", "stash", "pantry", "wants", "promises", "talk", "expired_pending"):
        if not isinstance(box.get(key), list):
            box[key] = []
    if not isinstance(box.get("last_gift_fps"), dict):
        box["last_gift_fps"] = {}
    if not isinstance(box.get("stats"), dict):
        box["stats"] = {}


def _money(state: Any) -> float:
    try:
        return max(0.0, float(getattr(getattr(state, "needs", None), "money", 0.0) or 0.0))
    except (TypeError, ValueError):
        return 0.0


def _set_meal_money(state: Any, value: float) -> None:
    state.needs.money = round(max(0.0, float(value)), 2)


def pocket_of(state: Any) -> float:
    box = ledger(state, create=False)
    if box is None:
        return 0.0
    try:
        return round(max(0.0, float(box.get("pocket") or 0.0)), 2)
    except (TypeError, ValueError):
        return 0.0


def _day_no(state: Any) -> int:
    try:
        return max(1, int(getattr(getattr(state, "career", None), "day_no", 1) or 1))
    except (TypeError, ValueError):
        return 1


def is_home_location(location: str) -> bool:
    """纯位置辅助：location 是否等于「家」。"""
    return str(location or "").strip() == "家"


def desk_place_kind(state: Any, cfg: Any = None) -> str:
    """她的小桌面与零食抽屉固定收纳在哪里：'dorm'（宿舍床位上床下桌）或 'home'（家里书桌）。

    - 大学全日制都住宿舍（四人间上床下桌），摆件/小垃圾/零食统一放宿舍桌面和抽屉；
    - 中学住宿生（困难档，clock.is_boarding=True）同理放宿舍；
    - 中学走读生（简单/普通档）没有宿舍床位，东西放在家里。
    """
    stage = ""
    try:
        try:
            from . import campus_runtime as _cr
        except ImportError:
            from sim import campus_runtime as _cr
        stage = str(_cr.stage_of_state(state) or "")
    except Exception:  # noqa: BLE001
        stage = str(getattr(getattr(state, "meta", None), "stage", "") or "")
    if stage in ("college", "大学"):
        return "dorm"

    diff = str(getattr(getattr(cfg, "world", None), "difficulty", "") or "") if cfg is not None else ""
    if not diff:
        diff = str(getattr(getattr(state, "meta", None), "difficulty", "") or "")
    try:
        from core import clock as _clock
    except ImportError:  # pragma: no cover
        from ..core import clock as _clock
    try:
        return "dorm" if _clock.is_boarding(diff) else "home"
    except Exception:  # noqa: BLE001 - 判不出是否住校时按走读保守处理
        return "home"


def _spot_label(place_label: str) -> str:
    return "宿舍" if str(place_label or "") == "宿舍" else "家"


def _in_spot(place_label: str) -> str:
    return "在宿舍" if _spot_label(place_label) == "宿舍" else "在家"


def _cabinet_label(place_label: str) -> str:
    return "宿舍桌下零食柜" if _spot_label(place_label) == "宿舍" else "家里零食柜"


def _taste_hash(key: str, day: str) -> int:
    return int(hashlib.md5((key + "|" + day).encode("utf-8")).hexdigest()[:6], 16)


# ---------------------------------------------------------------- 零花钱与饭钱

def maintenance(state: Any, now: datetime, ratio: float = 0.25,
                pocket_cap: float = 400.0, *,
                allowance_grants: int = 0) -> bool:
    """一次性拆分饭钱/零花钱 + 在引擎 1800 元生活费真实到账的那一轮按比例划进零花钱。

    不能只靠瞬时 day_no % 30 判定：引擎日结先按旧 day_no 发 +1800，同一拍末尾
    advance_day 就把 day_no + 1 了，插件随后跑 maintenance 时 day_no 已是 31。
    因此由调用方从本轮 tick 结果（result.notes 里的「生活费到账」）数出实际发钱
    笔数经 allowance_grants 传进来；没有真发钱就不搬周期份额。
    全程只在两笔余额之间搬钱，不凭空印钱。返回是否有改动。
    """
    box = ledger(state, create=True)
    if box is None:
        return False
    changed = False
    ratio = max(0.0, min(0.5, float(ratio)))
    pocket_cap = max(50.0, float(pocket_cap))
    meal = _money(state)

    initialized_now = False
    if not box.get("split_done"):
        move = round(min(max(0.0, meal * ratio), pocket_cap), 2)
        if move > 0:
            _set_meal_money(state, meal - move)
            box["pocket"] = round(pocket_of(state) + move, 2)
        box["split_done"] = True
        changed = True
        initialized_now = True

    grants = max(0, int(allowance_grants or 0))
    share = round(ALLOWANCE_GRANT * ratio, 2)
    # 初始拆分当拍若同轮已有 1800 到账，初始比例拆分已把这笔钱按比例算进去了，
    # 不再叠一轮周期划拨（同时避免老存档恰在 day_no=30 升级时首拍双倍搬空饭钱）。
    if grants > 0 and not initialized_now and share > 0:
        moved_any = False
        for _ in range(min(grants, 12)):
            pocket_now = pocket_of(state)
            room = max(0.0, pocket_cap - pocket_now)
            move = round(min(share, room, max(0.0, _money(state))), 2)
            if move <= 0:
                break
            _set_meal_money(state, _money(state) - move)
            box["pocket"] = round(pocket_now + move, 2)
            moved_any = True
        if moved_any:
            box["last_pocket_topup_day"] = _day_no(state)
            changed = True
    return changed


def quote_purchase(state: Any, price: float) -> Dict[str, Any]:
    """预算报价：零花钱优先，差额动用饭钱；不够守住饭钱底线就是 danger。"""
    box = ledger(state, create=False)
    pocket = pocket_of(state) if box is not None else 0.0
    meal = _money(state)
    p = round(max(0.0, float(price)), 2)
    use_pocket = round(min(pocket, p), 2)
    use_meal = round(max(0.0, p - use_pocket), 2)
    meal_after = round(meal - use_meal, 2)

    day_no = _day_no(state)
    rem = day_no % DAYS_PER_ALLOWANCE
    days_to_payday = (DAYS_PER_ALLOWANCE - rem) if rem else DAYS_PER_ALLOWANCE
    guard = round(max(MIN_MEAL_GUARD, days_to_payday * FOOD_FLOOR_PER_DAY), 1)

    if use_meal <= 0.0:
        level = "safe"
        reason = "零花钱够用，不用动吃饭的钱"
    elif meal_after >= guard:
        level = "tight"
        reason = "零花钱不够，动了一点饭钱，买完之后吃饭得省着点"
    else:
        level = "danger"
        reason = ("零花钱不够，动饭钱的话买完后只剩 %.0f 块饭钱，"
                  "撑不到下次发生活费，真下单就危险了" % max(0.0, meal_after))
    return {
        "price": p,
        "level": level,
        "use_pocket": use_pocket,
        "use_meal": use_meal,
        "pocket_before": round(pocket, 2),
        "pocket_after": round(pocket - use_pocket, 2),
        "meal_before": round(meal, 2),
        "meal_after": max(0.0, meal_after),
        "guard": guard,
        "reason": reason,
    }


def pay_for(state: Any, quote: Dict[str, Any]) -> None:
    """按 quote 扣两笔钱（调用方已确认 quote level 是 safe 或 tight）。"""
    box = ledger(state, create=True)
    if box is None:
        return
    box["pocket"] = round(max(0.0, pocket_of(state) - float(quote.get("use_pocket") or 0.0)), 2)
    _set_meal_money(state, _money(state) - float(quote.get("use_meal") or 0.0))


def refund_for(state: Any, quote: Dict[str, Any]) -> None:
    """把 pay_for 刚扣的两笔钱原额退回（扣款后入柜失败等异常兜底，避免吞钱）。"""
    box = ledger(state, create=False)
    if box is not None:
        box["pocket"] = round(pocket_of(state) + float(quote.get("use_pocket") or 0.0), 2)
    _set_meal_money(state, _money(state) + float(quote.get("use_meal") or 0.0))


def pocket_label(state: Any, now: datetime) -> str:
    """给余额提醒用的人话标签（不直接进 share.fact，供趋势/上下文）。"""
    box = ledger(state, create=False)
    p = pocket_of(state)
    m = _money(state)
    note = "零钱自由" if p >= 60 else ("零钱够花" if p >= 20 else "零花钱快见底")
    if m < 80:
        note += "、饭钱也有点紧"
    return "零花钱约 %.0f 元（%s），吃饭用的钱还有约 %.0f 元" % (p, note, m)


# ---------------------------------------------------------------- 事件、心愿与分享队列

def _next_id(box: Dict[str, Any]) -> str:
    seq = int(box.get("seq") or 0) + 1
    box["seq"] = seq
    return str(seq)


def _push_event(state: Any, now: datetime, text: str, valence: float,
                weight: float, meta: Optional[Dict[str, Any]] = None) -> None:
    m = {"stuff": True}
    if meta:
        m.update(meta)
    ev = LifeEvent(
        at=now.replace(microsecond=0).isoformat(),
        slot="home_stuff",
        kind="生活",
        valence=float(valence),
        text=text,
        tags=["生活", "小物"],
        meta=m,
        weight=float(weight),
    )
    try:
        row = ev.to_dict()
        row["meta"] = dict(m)
        state.push_recent(row)
    except Exception:  # noqa: BLE001 - 账本已记，事件行写不进也不该抛炸主链
        pass


def _queue_talk(state: Any, now: datetime, talk_id: str, fact: str, why: str,
                weight: float, valence_hint: str = "", *,
                ttl_sec: float = 7200.0) -> None:
    """把已经发生的事实（或明确「只是想要没买」的事实）放进待分享队列。

    文案都是「刚吃了/刚摆上桌」这类即时口吻，必须带时效：默认 2 小时内不说就翻篇。
    """
    box = ledger(state, create=False)
    if box is None or not fact:
        return
    talk = box["talk"]
    # 同 id 不重复入队
    if any(str(r.get("id")) == str(talk_id) for r in talk):
        return
    row = {
        "id": str(talk_id),
        "fact": str(fact)[:90],
        "why": str(why)[:60],
        "weight": round(float(weight), 3),
        "at": now.replace(microsecond=0).isoformat(),
        "ttl": float(ttl_sec),
    }
    if valence_hint:
        row["v"] = valence_hint
    talk.append(row)
    # 只保留最近 8 条没说的；说过的及时清掉，防陈旧小事突然翻出来讲
    alive = [r for r in talk if not r.get("spoken")][-8:]
    box["talk"] = alive


def _add_want(box: Dict[str, Any], key: str, name: str, price: float,
              kind: str, day: str) -> None:
    rows = [w for w in box["wants"] if str(w.get("key")) != str(key)]
    rows.insert(0, {"key": str(key), "name": str(name), "price": float(price),
                    "kind": str(kind), "day": str(day)})
    box["wants"] = rows[:WANT_CAP]


def _drop_want(box: Dict[str, Any], key: str) -> None:
    box["wants"] = [w for w in box["wants"] if str(w.get("key")) != str(key)]


def pending_talks(state: Any, now: datetime) -> List[Tuple[str, str, str, float]]:
    """给 voice/share.candidates 用的 (talk_id, why, fact, weight)。

    超过该条自带时效（默认 2 小时；心愿纠结类 6 小时）的不硬翻旧账，避免隔夜
    突然冒出一句「刚在宿舍拆了一包…」。容 5 分钟时钟回拨余量。
    """
    box = ledger(state, create=False)
    if box is None:
        return []
    out: List[Tuple[str, str, str, float]] = []
    now_ts = now.timestamp()
    for row in box["talk"]:
        if row.get("spoken"):
            continue
        try:
            at = datetime.fromisoformat(str(row.get("at") or ""))
            age = now_ts - at.timestamp()
            ttl = float(row.get("ttl") or 7200.0)
            if age > ttl or age < -300.0:
                continue
        except (ValueError, TypeError):
            continue
        fact = str(row.get("fact") or "").strip()
        if fact:
            out.append((str(row.get("id")), str(row.get("why") or "有件小事想跟你说"),
                        fact, float(row.get("weight") or 0.6)))
    return out


def mark_talked(state: Any, talk_id: str) -> None:
    if not talk_id:
        return
    box = ledger(state, create=False)
    if box is None:
        return
    for row in box["talk"]:
        if str(row.get("id")) == str(talk_id):
            row["spoken"] = True
    box["talk"] = [r for r in box["talk"] if not r.get("spoken")][-8:]


# ---------------------------------------------------------------- 桌面陈列

def _desk_row_to_stash(box: Dict[str, Any], row: Dict[str, Any], reason: str) -> None:
    box["stash"].append({
        "key": row.get("key"),
        "name": row.get("name"),
        "short": row.get("short") or row.get("name"),
        "reason": reason,
        "source_label": row.get("source_label") or "",
    })
    box["stash"] = box["stash"][-STASH_CAP:]


def _place_on_desk(state: Any, item: Trinket, now: datetime, *,
                   source: str = "self", source_label: str = "自己买的") -> Dict[str, Any]:
    """摆上桌面；满 5 件时优先把非你送的最旧一件收进抽屉。返回 {'placed': bool, ...}。"""
    box = ledger(state, create=True)
    assert box is not None
    desk = box["desk"]
    # 同款不重复摆两件
    for row in desk:
        if str(row.get("key")) == item.key:
            return {"placed": False, "duplicated_on_desk": True, "row": row, "evicted_name": ""}

    evicted_name = ""
    if len(desk) >= DESK_CAP:
        # 优先收掉最旧的一件非用户礼物，尽量把你送的东西留在明面上
        idx = None
        for i, row in enumerate(desk):
            if str(row.get("source") or "self") != "user_gift":
                idx = i
                break
        if idx is None:
            idx = 0
        victim = desk.pop(idx)
        evicted_name = str(victim.get("short") or victim.get("name") or "")
        _desk_row_to_stash(box, victim, "桌角摆满了，把位置腾出来收进抽屉")

    row = {
        "key": item.key,
        "name": item.name,
        "short": item.short,
        "price": item.price,
        "day": now.date().isoformat(),
        "fresh_until": (now.date() + timedelta(days=FRESH_DAYS)).isoformat(),
        "source": source,
        "source_label": source_label,
    }
    desk.append(row)
    _drop_want(box, item.key)
    return {"placed": True, "row": row, "evicted_name": evicted_name}


def _desk_labels(box: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    # 最近摆上桌的优先被看见
    for row in list(box["desk"])[-3:][::-1]:
        short = str(row.get("short") or row.get("name") or "").strip()
        if not short:
            continue
        if str(row.get("source") or "") == "user_gift":
            out.append("你送的" + short)
        else:
            out.append(short)
    return out


# ---------------------------------------------------------------- 买小垃圾

def plan_trinket(state: Any, now: datetime, rng: Any, *,
                 min_gap_days: int = 3, weekly_cap: int = 2) -> Optional[Trinket]:
    """挑一个还没摆上桌、最近没买过的小垃圾；受 3 天冷却和每周上限约束（纯计划不改账）。"""
    box = ledger(state, create=False)
    if box is None:
        return None
    stats = box["stats"]
    last_buy = str(stats.get("last_trinket_day") or "")
    today = now.date()
    if last_buy:
        try:
            gap_days = (today - date.fromisoformat(last_buy)).days
            if gap_days < min_gap_days:
                return None
        except ValueError:
            pass
    today = now.date()
    week_start = (today - timedelta(days=today.weekday())).isoformat()
    wk = str(stats.get("trinket_week") or "")
    used_this_week = int(stats.get("trinket_week_count") or 0) if wk == week_start else 0
    if used_this_week >= int(weekly_cap):
        return None

    desk_keys = {str(r.get("key")) for r in box["desk"]}
    recent_keys = set(stats.get("recent_trinket_keys") or [])
    pool = [t for t in TRINKETS if t.key not in desk_keys and t.key not in recent_keys]
    if not pool:
        pool = [t for t in TRINKETS if t.key not in desk_keys] or list(TRINKETS)
    return pool[int(rng.randrange(len(pool)))] if hasattr(rng, "randrange") else pool[0]


def commit_trinket(state: Any, item: Trinket, now: datetime, rng: Any, *,
                   quote: Dict[str, Any], used_meal_note: bool = False,
                   place_label: str = "家") -> Dict[str, Any]:
    """扣款已在 pay_for 做完；这里处理盲盒拆款、上桌或收抽屉、心情、事件与分享队列。"""
    box = ledger(state, create=True)
    assert box is not None
    placed = False
    blind_miss = False
    if item.blind and rng.random() < 0.22:
        blind_miss = True

    in_spot = _in_spot(place_label)
    if blind_miss:
        box["stash"].append({
            "key": item.key, "name": item.name + "（拆到的普通款）", "short": item.short,
            "reason": "盲盒拆到了没那么戳她的那一款", "source_label": "自己拆盲盒拆的",
        })
        box["stash"] = box["stash"][-STASH_CAP:]
        _drop_want(box, item.key)
        res = {"placed": False, "blind_miss": True}
        fact = ("买了一个%s，拆开来发现是没那中意的普通款，有点小失落，先收抽屉里了" % item.short)
        event_text = "%s拆了一个%s（%s），没拆到最喜欢的那款，收进抽屉了" % (in_spot, item.short, "盲盒")
        valence = -0.18
    else:
        res = _place_on_desk(state, item, now, source="self", source_label="自己买的")
        placed = bool(res.get("placed"))
        if placed:
            place_verb = "挂在书桌边上了" if item.form == "亚克力挂件" else "摆在书桌角落了"
            fact = "刚%s拆了个新到的%s，%s，看着心情挺好" % (in_spot, item.short, place_verb)
            event_text = "%s把新买的%s摆上书桌角落了" % (in_spot, item.short)
            if item.form == "亚克力挂件":
                event_text = "%s把新买的%s挂在书桌边了" % (in_spot, item.short)
            if res.get("evicted_name"):
                event_text += "，把原来的%s收进了抽屉" % res["evicted_name"]
            valence = 0.35
        else:
            fact = "又收了个%s，先和之前的放一起了" % item.short
            event_text = "新收了一个%s" % item.short
            valence = 0.15

    stats = box["stats"]
    today_iso = now.date().isoformat()
    stats["last_trinket_day"] = today_iso
    week_start = (now.date() - timedelta(days=now.date().weekday())).isoformat()
    if str(stats.get("trinket_week") or "") != week_start:
        stats["trinket_week"] = week_start
        stats["trinket_week_count"] = 0
    stats["trinket_week_count"] = int(stats.get("trinket_week_count") or 0) + 1
    recent = list(stats.get("recent_trinket_keys") or [])
    recent.append(item.key)
    stats["recent_trinket_keys"] = recent[-12:]

    needs = state.needs
    delta_mood = -0.02 if blind_miss else 0.03
    needs.mood = max(0.0, min(1.0, float(getattr(needs, "mood", 0.5)) + delta_mood))
    if used_meal_note and placed:
        fact = "刚%s拆了个新的%s摆上桌了，零花钱不够还动了一点饭钱，接下来得省着点花" % (in_spot, item.short)
        event_text += "，这单动了点饭钱"
    tid = "done_t_" + _next_id(box)
    _queue_talk(state, now, tid, fact[:60],
                "买了个喜欢的小东西或拆了个小玩意，想跟你随口说一声",
                0.76 if placed else 0.62)
    ev_meta: Dict[str, Any] = {"trinket_key": item.key}
    if placed and item.form and item.appearance:
        ev_meta["photo_trinket"] = item.key
        ev_meta["stuff_talk_id"] = tid
    _push_event(state, now, event_text, valence, 1.2, ev_meta)
    return {"placed": placed, "blind_miss": blind_miss, "talk_id": tid}


# ---------------------------------------------------------------- 零花钱补货与吃零食

def pantry_total(state: Any) -> int:
    box = ledger(state, create=False)
    if box is None:
        return 0
    return sum(max(0, int(r.get("count") or 0)) for r in box["pantry"])


def _add_to_pantry(box: Dict[str, Any], snack: Snack, packs: int, now: datetime,
                   from_user: bool = False) -> None:
    exp = (now.date() + timedelta(days=snack.shelf_days)).isoformat()
    for row in box["pantry"]:
        if str(row.get("skey")) == snack.key:
            row["count"] = min(PANTRY_CAP, int(row.get("count") or 0) + packs)
            # 合并批次按更早过期算，防吃过期
            old_exp = str(row.get("expires_day") or exp)
            row["expires_day"] = min(old_exp, exp)
            row["from_user"] = bool(row.get("from_user")) or from_user
            return
    box["pantry"].append({
        "skey": snack.key, "name": snack.name, "short": snack.short,
        "food_key": snack.food_key, "kind": snack.kind,
        "portion": snack.portion, "smelly": snack.smelly,
        "count": min(PANTRY_CAP, packs), "unit": snack.unit,
        "bought_day": now.date().isoformat(), "expires_day": exp,
        "from_user": from_user,
    })


def plan_restock(state: Any, now: datetime, rng: Any, *,
                 min_days_between: int = 3) -> Optional[Dict[str, Any]]:
    """零食少于 5 包、距上次补货满 3 天时，计划补 4～6 件便宜小零食（总花费约 10～22 元）。"""
    box = ledger(state, create=False)
    if box is None or pantry_total(state) >= 5:
        return None
    stats = box["stats"]
    last = str(stats.get("last_restock_day") or "")
    if last:
        try:
            if (now.date() - date.fromisoformat(last)).days < min_days_between:
                return None
        except ValueError:
            pass
    target = min(6, max(4, PANTRY_CAP - pantry_total(state)))
    chosen: List[Tuple[Snack, int]] = []
    # 70% 偏日常小零嘴，30% 带饮料；控制在 6 件以内、总价亲民
    bag_pool = [s for s in SNACKS if s.kind == "snack"]
    drink_pool = [s for s in SNACKS if s.kind == "drink"]
    budget_left = 26.0
    for _ in range(target):
        use_drink = rng.random() < 0.28 and not any(s.kind == "drink" for s, _ in chosen)
        src = drink_pool if use_drink else bag_pool
        s = src[int(rng.randrange(len(src)))]
        if s.price > budget_left and chosen:
            continue
        merged = False
        for i, (old_s, cnt) in enumerate(chosen):
            if old_s.key == s.key and cnt < 3:
                chosen[i] = (old_s, cnt + 1)
                merged = True
                break
        if not merged:
            chosen.append((s, 1))
        budget_left -= s.price
        if budget_left < 1.5:
            break
    if not chosen:
        return None
    price = round(sum(s.price * c for s, c in chosen), 2)
    names = []
    for s, c in chosen:
        names.append(s.short + ("（%d 件）" % c if c > 1 else ""))
    return {"items": chosen, "price": price, "names": names}


def commit_restock(state: Any, plan: Dict[str, Any], now: datetime,
                   quote: Dict[str, Any], *, from_user: bool = False,
                   place_label: str = "家") -> None:
    """把计划买的零食放进她的零食柜（宿舍桌下柜或家里）并写事件与趋势（扣款已由 pay_for 完成或送礼免单）。"""
    box = ledger(state, create=True)
    assert box is not None
    for s, cnt in plan["items"]:
        if pantry_total(state) >= PANTRY_CAP:
            break
        room = PANTRY_CAP - pantry_total(state)
        add_n = max(0, min(int(cnt), room))
        if add_n:
            _add_to_pantry(box, s, add_n, now, from_user=from_user)
    stats = box["stats"]
    stats["last_restock_day"] = now.date().isoformat()

    shorts = "、".join(s.short for s, _ in plan["items"][:3])
    cab = _cabinet_label(place_label)
    in_spot = _in_spot(place_label)
    spot_name = _spot_label(place_label)
    if from_user:
        fact = "收到了你买的零食，里面有%s，塞满%s了" % (shorts, cab)
        why = "你给她买的零食到了，想跟你说一声收到了"
        weight = 0.8
    else:
        if str(quote.get("level")) == "tight":
            fact = "%s补了几样小零食，有%s，零花钱不够还垫了饭钱，有点心疼" % (in_spot, shorts)
        else:
            fact = "%s快见底了，刚补了一批，有%s，已经码进柜子里了" % (cab, shorts)
        why = "%s的零食补货到了，想跟你说一声" % spot_name
        weight = 0.68
    tid = "done_s_" + _next_id(box)
    _queue_talk(state, now, tid, fact[:85], why, weight)
    _push_event(state, now, "%s补了零食进柜子：%s" % (in_spot, shorts), 0.25, 1.1)
    for s, _ in plan["items"]:
        _drop_want(box, s.key)


def _choose_snack_row(box: Dict[str, Any], state: Any, now: datetime,
                      rng: Any) -> Optional[Dict[str, Any]]:
    rows = [r for r in box["pantry"] if int(r.get("count") or 0) > 0]
    if not rows:
        return None
    hunger = float(getattr(state.needs, "hunger", 0.5) or 0.5)
    stress = float(getattr(state.needs, "stress", 0.4) or 0.4)
    weights = []
    for r in rows:
        w = 1.0
        k = str(r.get("kind") or "snack")
        if k == "drink" and hunger > 0.7:
            w = 0.6  # 很饿时更想吃点顶饿的而不是灌水
        if stress >= 0.6 and r.get("skey") in ("dark_choco", "cake_roll", "steam_cake", "cucumber_chips"):
            w *= 1.5  # 压力大一点时更馋甜和薯片
        if now.hour >= 21 and r.get("kind") == "drink":
            w *= 0.25  # 晚上九点后少灌冰饮料，免得太离谱
        if rng.random() < 0.15 and not r.get("smelly"):
            w *= 1.3
        weights.append(max(0.05, w))
    total = sum(weights)
    roll = rng.random() * total
    for row, w in zip(rows, weights):
        roll -= w
        if roll <= 0:
            return row
    return rows[-1]


def plan_eat(state: Any, now: datetime, rng: Any, *,
             daily_limit: int = 2) -> Optional[Dict[str, Any]]:
    """在家挑一件要拆的零食/饮料（纯计划；只有投喂成功或本地降级后才 commit）。"""
    box = ledger(state, create=False)
    if box is None or daily_limit <= 0 or pantry_total(state) <= 0:
        return None
    stats = box["stats"]
    today_iso = now.date().isoformat()
    if str(stats.get("snack_day") or "") != today_iso:
        stats["snack_day"] = today_iso
        stats["snack_count"] = 0
    if int(stats.get("snack_count") or 0) >= int(daily_limit):
        return None
    last_at = str(stats.get("last_snack_at") or "")
    last_fail = str(stats.get("last_eat_fail_at") or "")
    for stamp in (last_at, last_fail):
        if stamp:
            try:
                since_min = (now - datetime.fromisoformat(stamp)).total_seconds() / 60.0
                if since_min < SNACK_MIN_GAP_MIN:
                    return None
            except ValueError:
                pass
    row = _choose_snack_row(box, state, now, rng)
    if row is None:
        return None
    skey = str(row.get("skey"))
    spec = SNACK_BY_KEY.get(skey)
    if spec is None:
        return None
    day_seed = _taste_hash(skey, today_iso)
    # 约 1/8 概率这包一般般/踩雷，给聊天一点真实小情绪，但不当主旋律
    mediocre = (day_seed % 8 == 0)
    return {
        "skey": skey, "name": row["name"], "short": row.get("short") or row["name"],
        "food_key": spec.food_key, "kind": spec.kind,
        "portion": float(row.get("portion") or spec.portion),
        "smelly": bool(row.get("smelly") or spec.smelly),
        "unit": str(row.get("unit") or spec.unit),
        "from_user": bool(row.get("from_user")),
        "mediocre": mediocre,
    }


def bridge_action(plan: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    """给 body_bridge.write 的动作：只传英文精确 key 与 portion，绝不传中文模糊名。"""
    seq_ts = int(now.timestamp() * 1000)
    return {
        "op": "log_meal",
        "items": [str(plan["food_key"])],
        "meal_kind": str(plan.get("kind") or "snack"),
        "portion": float(plan.get("portion") or 0.5),
        "note": str(plan.get("name") or "")[:60],
        "request_id": "stuff-eat-%s-%d" % (plan.get("skey"), seq_ts),
    }


def commit_eat(state: Any, plan: Dict[str, Any], now: datetime, *,
               place_label: str = "家") -> None:
    """投喂成功（或身体不在线的本地降级）后扣库存、记事件、入分享队列。"""
    box = ledger(state, create=True)
    assert box is not None
    skey = str(plan["skey"])
    remain_to_take = 1
    left_rows = []
    for row in box["pantry"]:
        if str(row.get("skey")) == skey and remain_to_take > 0 and int(row.get("count") or 0) > 0:
            row["count"] = int(row.get("count") or 0) - 1
            remain_to_take -= 1
        if int(row.get("count") or 0) > 0:
            left_rows.append(row)
    box["pantry"] = left_rows

    stats = box["stats"]
    today_iso = now.date().isoformat()
    stats["snack_day"] = today_iso
    stats["snack_count"] = int(stats.get("snack_count") or 0) + 1
    stats["last_snack_at"] = now.replace(microsecond=0).isoformat()

    short = str(plan.get("short") or plan.get("name"))
    unit = str(plan.get("unit") or "包")
    in_spot = _in_spot(place_label)
    if "巧克力" in short:
        eat_phrase = "%s吃了块%s" % (in_spot, short)
    elif "糖" in short and "蛋糕" not in short and "饼干" not in short:
        eat_phrase = "%s吃了颗%s" % (in_spot, short)
    elif plan.get("kind") == "drink":
        eat_phrase = "%s开了瓶%s喝" % (in_spot, short)
    elif short == "果冻":
        eat_phrase = "%s吸了袋%s" % (in_spot, short)
    else:
        eat_phrase = "%s拆了一%s%s吃" % (in_spot, unit, short)

    if plan.get("from_user"):
        tail = "，是你买的，挺好吃的"
        event_txt = "%s吃了你给她买的%s" % (in_spot, short)
        valence = 0.3
    elif plan.get("mediocre"):
        tail = "，这包吃起来一般般"
        event_txt = "%s拆了包%s，口感一般" % (in_spot, short)
        valence = -0.08
    else:
        tail = "，解馋了"
        event_txt = "%s吃了份%s解馋" % (in_spot, short)
        valence = 0.2
    fact = (eat_phrase + tail)[:58]

    needs = state.needs
    # 本地轻度反馈；身体在线时主饥饿仍由身体接管
    needs.hunger = max(0.0, min(1.0, float(getattr(needs, "hunger", 0.5)) - 0.07))
    needs.mood = max(0.0, min(1.0, float(getattr(needs, "mood", 0.5)) + (0.02 if valence > 0 else 0.0)))

    tid = "done_e_" + _next_id(box)
    _queue_talk(state, now, tid, fact, "刚%s吃了点小零食/饮料，想随口分享一句" % in_spot, 0.57)
    _push_event(state, now, event_txt, valence, 0.9, {"snack_key": skey})


def drop_expired(state: Any, now: datetime) -> List[str]:
    """清理过期零食；只返回这次清掉的展示名（由调用方决定是否在家生成事件）。"""
    box = ledger(state, create=False)
    if box is None:
        return []
    last = str(box.get("last_expire_day") or "")
    today_iso = now.date().isoformat()
    if last == today_iso:
        return []
    box["last_expire_day"] = today_iso
    expired_names: List[str] = []
    keep = []
    for row in box["pantry"]:
        exp = str(row.get("expires_day") or "")
        if exp and exp < today_iso and int(row.get("count") or 0) > 0:
            expired_names.append(str(row.get("short") or row.get("name")))
            # 过期直接整行清掉（保质期到了这一批不吃）
            continue
        keep.append(row)
    box["pantry"] = keep
    if expired_names:
        pend = list(box.get("expired_pending") or [])
        for n in expired_names:
            if n not in pend:
                pend.append(n)
        box["expired_pending"] = pend[:6]
    return expired_names


def expired_pending(state: Any) -> List[str]:
    box = ledger(state, create=False)
    return list(box.get("expired_pending") or []) if box else []


def flush_expired_pending(state: Any, now: datetime, *, place_label: str = "家") -> bool:
    """她回到收纳地（宿舍/家里）发现过期零食扔掉了，生成一次真实事件与趋势。"""
    box = ledger(state, create=False)
    if box is None or not box.get("expired_pending"):
        return False
    names = "、".join(str(x) for x in box["expired_pending"][:2])
    box["expired_pending"] = []
    back_spot = "回宿舍翻了下桌下零食柜" if _spot_label(place_label) == "宿舍" else "回家翻了下零食柜"
    fact = "%s，发现%s放太久过期了，只能扔掉了，有点心疼" % (back_spot, names)
    _queue_talk(state, now, "done_exp_" + _next_id(box), fact, "发现囤的零食过期扔了，有点可惜", 0.64)
    _push_event(state, now, "%s把过期的零食扔掉了（%s）" % (_in_spot(place_label), names), -0.15, 1.0)
    return True


# ---------------------------------------------------------------- 花钱危险的「只是想买」

def commit_caution(state: Any, item_name: str, item_key: str, item_kind: str,
                   price: float, quote: Dict[str, Any], now: datetime) -> bool:
    """danger 硬闸：只记心愿与「只想买、下单危险」的事实，绝不扣钱、不摆上、不进零食柜。

    每天最多生成一条「想买但危险」的说话趋势，避免每天为同一个贵东西反复磨你。
    返回是否新生成了说话趋势。
    """
    box = ledger(state, create=True)
    if box is None:
        return False
    _add_want(box, item_key, item_name, price, item_kind, now.date().isoformat())

    today_iso = now.date().isoformat()
    p_now = pocket_of(state)
    m_now = _money(state)
    # 心愿事实是「只看不买」，进趋势提醒给 planner 时模型能看到为什么危险
    should_talk = (str(box.get("last_caution_day") or "") != today_iso)
    if should_talk:
        box["last_caution_day"] = today_iso
        fact = (
            "看中了%s但根本没下单：零花钱只剩%.0f块，饭钱还有%.0f块，"
            "要是真买会把吃饭的钱挤没，太冒险了，只能先记着以后再说"
            % (str(item_name)[:10], p_now, m_now)
        )
        # 0.6 权重，不盖过其他更自然的日常分享；caution_ 前缀供测试与审计识别
        _queue_talk(state, now, "caution_" + _next_id(box), fact,
                    "有个挺想要的东西但没钱买，自己纠结要不要跟你说说（注意：还没买）", 0.60,
                    ttl_sec=21600.0)
    return should_talk


# ---------------------------------------------------------------- 你答应给她买的（礼物绑定）

_PROMISE_WORDS = (
    "给你买", "给你带", "送你", "给你整", "给你下单", "给你弄一个", "给你弄个",
    "我给你买", "我给你带", "我给你整", "我送你", "答应给你买", "说好了给你买",
)
_NEG_WORDS = (
    "不给你买", "不给你带", "不送你", "不买", "别买", "先别买", "没钱买",
    "买不起", "再说吧", "以后再说", "下次吧", "不一定", "我自己买", "给我自己买",
    "借钱给你买", "不是给你买", "不是我给你买",
)
_REF_WORDS = ("你说的那个", "刚才那个", "刚刚那个", "那个东西", "那个吧", "就买那个", "要那个")
_QUESTION_HINTS = (
    "吗", "呢", "？", "?", "凭什么", "为什么",
    "好不好", "怎么样", "行不行", "要不要", "考虑",
)
#: 过去时间 + 近距离送买动作：指的是以前买过的礼物，不是新承诺
_PAST_PROMISE_RE = re.compile(
    r"(昨天|前天|大前天|上周|上次|上个星期|之前|以前|先前|上个月).{0,10}"
    r"(给你买|给你带|送你|我给你买|我送你|给你整)"
)
#: 已在追问收到货/用起来的反馈：东西早就给过了，不再当新礼物送一遍
_RECEIVED_HINTS = ("收到了", "收到没", "还喜欢", "还在用", "用完了")


def _wardrobe_pool():
    """延迟导入衣柜池，避免 wardrobe -> stuff 的模块级循环引用。"""
    try:
        from . import wardrobe as _w
    except ImportError:  # pragma: no cover - 单测以插件目录为根
        from sim import wardrobe as _w
    return _w


def match_gift_promise(text: str, state: Any, *, allow_clothes: bool = True) -> Optional[Dict[str, Any]]:
    """本地规则识别「我答应给她买某个东西」：否定/疑问/过去已买句不绑，返回池内条目。

    只认内置摆件、零食品类池、衣柜衣物池（外加她 wants 心愿单里的物品）。
    `allow_clothes=False` 时直接排除衣物池（含衣物心愿与指代），不会把同句里的摆件/零食也带丢。
    先匹配她的近期心愿 `wants`，再匹配全池关键词，最后处理「就给你买那个吧」这类指代。
    """
    t = re.sub(r"\s+", "", str(text or ""))
    if not t or any(w in t for w in _NEG_WORDS):
        return None
    if not any(w in t for w in _PROMISE_WORDS):
        return None
    # 疑问/反问与商量试探语气保守放行（宁可少绑，不可把反问或「好不好」当承诺）
    if any(q in t for q in _QUESTION_HINTS):
        return None
    # 过去式（「昨天给你买的…」「上次给你买的…」）和已收到追问不是新送礼承诺
    if _PAST_PROMISE_RE.search(t) or any(h in t for h in _RECEIVED_HINTS):
        return None

    wmod = _wardrobe_pool()
    box = ledger(state, create=False)
    wants = list(box.get("wants") or []) if box else []

    def _match_by_keys(keys: Sequence[str]) -> Optional[Dict[str, Any]]:
        best: Optional[Tuple[int, Dict[str, Any]]] = None
        for k in keys:
            if not allow_clothes and k.startswith("cl:"):
                continue
            if k.startswith("tr:"):
                spec = TRINKET_BY_KEY.get(k[3:])
                if not spec:
                    continue
                words = list(spec.keywords) + [spec.short, spec.name]
                kind, price = "trinket", spec.price
            elif k.startswith("sn:"):
                spec = SNACK_BY_KEY.get(k[3:])
                if not spec:
                    continue
                words = list(spec.keywords) + [spec.short, spec.name]
                kind, price = "snack", spec.price
            elif k.startswith("cl:"):
                spec = wmod.CLOTH_BY_KEY.get(k[3:])
                if not spec:
                    continue
                words = list(spec.keywords) + [spec.short, spec.name]
                kind, price = "clothes", spec.price
            else:
                continue
            for w in words:
                if w and w in t:
                    score = len(w)
                    cand = {"kind": kind, "key": spec.key, "name": spec.name,
                            "short": spec.short, "price": price}
                    if best is None or score > best[0]:
                        best = (score, cand)
        return best[1] if best else None

    # 1) 她心愿单里的东西优先（用户最可能回应她刚念叨过的东西）
    want_keys = []
    for w in wants:
        prefix = {"trinket": "tr:", "clothes": "cl:"}.get(str(w.get("kind")), "sn:")
        want_keys.append(prefix + str(w.get("key")))
    hit = _match_by_keys(want_keys)
    if hit:
        return hit

    # 2) 全池具体关键词匹配
    all_keys = (["tr:" + t_.key for t_ in TRINKETS]
                + ["sn:" + s_.key for s_ in SNACKS]
                + ["cl:" + c.key for c in wmod.CLOTHES])
    hit = _match_by_keys(all_keys)
    if hit:
        return hit

    # 3) 指代「那个」+ 心愿单非空
    if wants and any(r in t for r in _REF_WORDS):
        w = wants[0]
        k = str(w.get("key") or "")
        kind = str(w.get("kind") or "")
        if kind == "clothes" and allow_clothes and k in wmod.CLOTH_BY_KEY:
            sp = wmod.CLOTH_BY_KEY[k]
            return {"kind": "clothes", "key": sp.key, "name": sp.name, "short": sp.short, "price": sp.price}
        if kind == "trinket" and k in TRINKET_BY_KEY:
            sp = TRINKET_BY_KEY[k]
            return {"kind": "trinket", "key": sp.key, "name": sp.name, "short": sp.short, "price": sp.price}
        if k in SNACK_BY_KEY:
            sp = SNACK_BY_KEY[k]
            return {"kind": "snack", "key": sp.key, "name": sp.name, "short": sp.short, "price": sp.price}
    return None


def add_promise(state: Any, matched: Dict[str, Any], text: str, now: datetime,
                msg_id: str = "") -> bool:
    """登记一条「你答应给她买」的承诺，2～6 小时后且她在家时才拆包入账。不扣她的钱。"""
    box = ledger(state, create=True)
    if box is None:
        return False
    fp = hashlib.md5(("%s|%s|%s" % (msg_id, text.strip()[:40], now.strftime("%Y%m%d"))).encode("utf-8")).hexdigest()[:12]
    fps = box["last_gift_fps"]
    now_ts = now.timestamp()
    for k, ts in list(fps.items()):
        try:
            if now_ts - float(ts) > 86400.0:
                fps.pop(k, None)
        except (TypeError, ValueError):
            fps.pop(k, None)
    if fp in fps:
        return False
    fps[fp] = now_ts

    pending = [p for p in box["promises"] if not p.get("done")]
    # 同一件东西还没收到的承诺不重复挂两条
    for p in pending:
        if str(p.get("key")) == str(matched.get("key")) and str(p.get("kind")) == str(matched.get("kind")):
            return False
    delay_hours = 2.0 + (int(fp[:4], 16) % 240) / 60.0  # 确定性伪随机 2～6 小时
    due = now + timedelta(hours=delay_hours)
    entry = {
        "id": "gift_" + _next_id(box),
        "key": str(matched["key"]),
        "name": str(matched["name"]),
        "short": str(matched.get("short") or matched["name"]),
        "kind": str(matched["kind"]),
        "price": float(matched.get("price") or 0.0),
        "at": now.replace(microsecond=0).isoformat(),
        "due_at": due.replace(microsecond=0).isoformat(),
        "done": False,
    }
    box["promises"].append(entry)
    box["promises"] = box["promises"][-PROMISE_CAP:]
    # 已是承诺状态的东西从「还没买心愿」里拿掉，避免又自己花钱重复买
    _drop_want(box, matched["key"])
    return True


def due_promises(state: Any, now: datetime) -> List[Dict[str, Any]]:
    """返回到期未收货的承诺并标记完成（调用方保证她此刻在家再调用）。"""
    box = ledger(state, create=False)
    if box is None:
        return []
    now_iso = now.replace(microsecond=0).isoformat()
    due: List[Dict[str, Any]] = []
    kept = []
    for p in box["promises"]:
        if not p.get("done") and str(p.get("due_at") or "") <= now_iso:
            p["done"] = True
            due.append(dict(p))
        elif not p.get("done"):
            kept.append(p)
    box["promises"] = kept
    return due


def commit_promise(state: Any, promise: Dict[str, Any], now: datetime, rng: Any, *,
                   place_label: str = "家") -> bool:
    """把「你答应给我买的」真正摆上她的书桌或放进零食柜，来源标你送的，不扣她钱。"""
    box = ledger(state, create=True)
    if box is None:
        return False
    kind = str(promise.get("kind"))
    name = str(promise.get("name") or "")
    short = str(promise.get("short") or name)
    in_spot = _in_spot(place_label)
    placed_desk = False

    if kind == "trinket":
        spec = TRINKET_BY_KEY.get(str(promise.get("key") or ""))
        if spec is None:
            return False
        res = _place_on_desk(state, spec, now, source="user_gift", source_label="你答应给我买的")
        placed_desk = bool(res.get("placed"))
        if res.get("placed"):
            fact = "收到了你答应给我买的%s，已经拆开摆在书桌上了，特别显眼" % short
            ev_txt = "%s拆开了你给她买的%s，摆上了书桌" % (in_spot, short)
            if res.get("evicted_name"):
                ev_txt += "，把原来的%s挪进抽屉" % res["evicted_name"]
            valence = 0.65
        else:
            # 桌上已有同款：你送的这个先收在抽屉里，不弄丢
            row = {
                "key": spec.key, "name": spec.name, "short": spec.short,
                "reason": "桌上已经有同款了，你送的这个先收进抽屉",
                "source_label": "你答应给我买的",
            }
            box["stash"].append(row)
            box["stash"] = box["stash"][-STASH_CAP:]
            fact = "收到了你答应给我买的%s，桌上已经有同款了，先小心收在抽屉里啦" % short
            ev_txt = "%s收到了你给她买的%s，收进了抽屉" % (in_spot, short)
            valence = 0.5
    elif kind == "clothes":
        wmod = _wardrobe_pool()
        spec = wmod.CLOTH_BY_KEY.get(str(promise.get("key") or ""))
        if spec is None:
            return False
        ok, fact, ev_txt = wmod.commit_gift(state, spec, now, place_label=place_label)
        if not ok:
            return False
        valence = 0.65
    else:
        spec = SNACK_BY_KEY.get(str(promise.get("key") or ""))
        if spec is None:
            return False
        packs = 2 if pantry_total(state) <= PANTRY_CAP - 2 else 1
        _add_to_pantry(box, spec, packs, now, from_user=True)
        fact = "收到了你买的%s，放在%s里了，%s就能拆来吃" % (short, _cabinet_label(place_label), in_spot)
        ev_txt = "%s把你给她买的%s收进了零食柜" % (in_spot, short)
        valence = 0.55

    needs = state.needs
    needs.mood = max(0.0, min(1.0, float(getattr(needs, "mood", 0.5)) + 0.08))
    tid = "done_g_" + _next_id(box)
    _queue_talk(state, now, tid, fact[:88], "收到了你答应给她买的东西，想认真跟你说一声收到", 0.86)
    ev_meta: Dict[str, Any] = {"user_gift": True}
    if kind == "trinket":
        ev_meta["trinket_key"] = spec.key
        if spec.form and spec.appearance and placed_desk:
            ev_meta["photo_trinket"] = spec.key
            ev_meta["stuff_talk_id"] = tid
    _push_event(state, now, ev_txt, valence, 1.4, ev_meta)
    return True


# ---------------------------------------------------------------- 对话注入摘要

def summary_text(state: Any, now: datetime, *, at_home: bool, slot_kind: str = "",
                 place_label: str = "家") -> str:
    """只在她真在收纳地（宿舍或家里）且醒着时给出一行「手边小物」事实；不在场返回空串。"""
    if not at_home or slot_kind in ("sleep", "class", "study", "exam"):
        return ""
    box = ledger(state, create=False)
    if box is None:
        return ""
    is_dorm = _spot_label(place_label) == "宿舍"
    parts: List[str] = []
    labels = _desk_labels(box)
    if labels:
        parts.append(("宿舍床位书桌角摆着" if is_dorm else "书桌角摆着") + "、".join(labels[:2]))
    p_names = [str(r.get("short") or r.get("name")) for r in box["pantry"][:2] if int(r.get("count") or 0) > 0]
    if p_names:
        parts.append(("宿舍桌下零食柜里有" if is_dorm else "家里零食柜里有") + "、".join(p_names))
    # 最近刚吃到一半的分享线索不进手边行（由「刚才」事件行承担），这里只给可见物件
    # 余额提醒：有想要但没敢买的东西时，把「只是想买、真下单就危险」的事实一起递给模型
    want_rows = list(box.get("wants") or [])
    if want_rows:
        w0 = want_rows[0]
        q = quote_purchase(state, float(w0.get("price") or 0.0))
        if q["level"] == "danger":
            parts.append("她有点想要%s但还没买（零花钱约%d元，真买会动到吃饭钱，不划算）"
                         % (str(w0.get("short") or w0.get("name"))[:8], int(pocket_of(state))))
        elif q["level"] == "tight" and pocket_of(state) < 15:
            parts.append("零花钱只剩约%d元，看中的%s要想买就得省饭钱" % (int(pocket_of(state)), str(w0.get("name"))[:6]))
    out = "；".join(parts)
    if len(out) > 90:
        out = out[:88].rstrip("、，；") + "…"
    return out
