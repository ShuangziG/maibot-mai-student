# -*- coding: utf-8 -*-
"""插件配置与 WebUI 中文标签。

约定：每个配置节是一个 PluginConfigBase 子类，字段用 setting() 带上中文
label 与 hint，宿主据此自动生成配置页。选择型字段的**值本身就是中文**（下拉框显示的
文字即字段值），内部代码用英文 token，边界处经 *_token() 翻译；旧英文值由
*_normalize 归一化，不会丢。config_version 与插件版本同步推进——改了本节结构就要抬
版本号，宿主会按新默认值做骨架迁移。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import field_validator

from maibot_sdk import Field, PluginConfigBase

CONFIG_VERSION = "1.7.0"


def setting(label: str, **kwargs):
    """SDK 字段 + 中文显示名。hint 用 description，方便配置页直接解释。"""
    extra = kwargs.pop("json_schema_extra", {})
    return Field(
        json_schema_extra={"label": label, "hint": kwargs.get("description", ""), **extra},
        **kwargs,
    )


# ---- 选择字段的中文枚举 ↔ 内部 token ---------------------------------------
# 配置值直接用中文：宿主配置页的下拉框把字段值本身当显示文字，只有值是中文
# 才能弹出中文选项（json_schema_extra 里的 choices 宿主不认，写了也没用）。
# 存档与代码内部一律用英文 token，边界处经 *_token() 翻译；旧版英文值由
# 各字段的 *_normalize 归一化成中文，老 config.toml 不会失效。

_DIFFICULTY_LEGACY = {"easy": "简单", "normal": "普通", "hard": "困难"}
_STAGE_LEGACY = {"auto": "自动", "junior": "初中", "senior": "高中", "college": "大学"}
_EVENING_LEGACY = {"auto": "自动", "school": "上晚自习", "loose": "放学回家"}
_TERM_LEGACY = {1: "上学期", 2: "下学期", "1": "上学期", "2": "下学期"}
_TASK_LEGACY = {"planner": "规划器（planner）", "utils": "工具（utils）"}


def _pick(value: Any, table: dict, default: str) -> str:
    text = str(value if value is not None else "").strip()
    return table.get(text) or (text if text in table.values() else default)


def difficulty_normalize(value: Any) -> str:
    """难度：旧英文值翻成中文，不认识的回落普通。"""
    return _pick(value, _DIFFICULTY_LEGACY, "普通")


def difficulty_token(value: Any) -> str:
    """中文/旧英文难度名 → 内部 token（easy / normal / hard）。"""
    text = str(value or "").strip()
    if text in _DIFFICULTY_LEGACY:          # 旧英文值本来就是 token
        return text
    return {v: k for k, v in _DIFFICULTY_LEGACY.items()}.get(text, "normal")


def stage_normalize(value: Any) -> str:
    """学段：旧英文值翻成中文，不认识的回落自动。"""
    return _pick(value, _STAGE_LEGACY, "自动")


def evening_normalize(value: Any) -> str:
    """放学后安排：旧英文值翻成中文，不认识的回落自动。"""
    return _pick(value, _EVENING_LEGACY, "自动")


def evening_token(value: Any) -> str:
    """中文/旧英文安排 → 内部 token（auto / school / loose），非法值按 auto。"""
    return {v: k for k, v in _EVENING_LEGACY.items()}.get(str(value or "").strip(), "auto")


def term_normalize(value: Any) -> str:
    """学期：旧数字值翻成中文，不认识的回落上学期。"""
    return _pick(value, {str(k): v for k, v in _TERM_LEGACY.items()}, "上学期")


def term_token(value: Any) -> int:
    """中文/旧数字学期名 → 内部序号（1 上学期 / 2 下学期）。"""
    return {"上学期": 1, "下学期": 2}.get(str(value or "").strip(), 1)


def task_normalize(value: Any, default: str) -> str:
    """模型任务：旧英文任务名翻成中文，不认识的回落默认档。"""
    text = str(value if value is not None else "").strip()
    if text in _TASK_LEGACY:
        return _TASK_LEGACY[text]
    return text if text in _TASK_LEGACY.values() else default


def _task_token(value: Any, default: str) -> str:
    """中文任务名 → 宿主任务 token（planner / utils）。"""
    return {v: k for k, v in _TASK_LEGACY.items()}.get(str(value or "").strip(), default)


def group_mode_normalize(value: Any) -> str:
    """群名单模式：兼容旧英文 whitelist/blacklist，统一成中文「白名单」/「黑名单」。"""
    return "黑名单" if str(value or "").strip().lower() in ("blacklist", "黑名单") else "白名单"


class PluginSection(PluginConfigBase):
    __ui_label__ = "插件信息"
    config_version: str = setting(
        "配置版本",
        default=CONFIG_VERSION,
        description="配置结构变更时更新。当前安装的插件版本见页面顶部。",
        json_schema_extra={"disabled": True},
    )


class WorldSection(PluginConfigBase):
    """世界设定：一局只开一次，中途改难度会重建校历。"""

    __ui_label__ = "世界设定"

    enabled: bool = setting(
        "启用日程引擎",
        default=True,
        description="关掉后她的时间就停在原地，也不会再主动说话，存档还在。",
    )
    student_name: str = setting(
        "她的名字",
        default="麦麦",
        min_length=1,
        description="课表、点名、老师喊的都是这个名字。留空会退回人设里的名字。",
    )
    difficulty: Literal["简单", "普通", "困难"] = setting(
        "难度",
        default="普通",
        description="简单：走读五天，没有早晚自习。普通：走读五天，有早自习和一节晚自习。困难：住宿六天，早自习加两节晚自习。",
    )
    stage: Literal["自动", "初中", "高中", "大学"] = setting(
        "学段",
        default="自动",
        description="初中三年、高中三年或大学四年。自动：新存档按 MaiBot 当前人设判断，线索不够时从高中开始；旧存档保持原学段。",
    )
    grade: Literal[1, 2, 3, 4] = setting(
        "起始年级",
        default=1,
        description="按学段解释：初中初一至初三，高中高一至高三，大学大一至大四；超出当前学段时按学段上限归一。",
    )
    major: str = setting(
        "大学专业",
        default="自动",
        description="仅大学新生使用。选「自动」时优先取人设里明确的现读专业，再没有按世界种子稳定分配；也可直接选一个专业。开局定一次，不随打开页面变化。",
        json_schema_extra={"placeholder": "自动（按人设或世界种子分配）"},
    )
    term: Literal["上学期", "下学期"] = setting(
        "起始学期",
        default="上学期",
        description="上学期从秋季开学算起，下学期从春季开学算起。",
    )
    seed: int = setting(
        "世界种子",
        default=0,
        ge=0,
        description="0 就是开局时随机定一个，定下来不再变。种子和开学日期都一样的话，后面发生的事会一模一样。",
    )
    semester_start: str = setting(
        "学期起始日",
        default="",
        description="按 YYYY-MM-DD 填。不填就自动用开学季里最近的那个周一；开启下方「学期与真实日期同步」时由真实校历决定。",
    )
    sync_calendar: bool = setting(
        "学期与真实日期同步",
        default=False,
        description="默认关闭，旧档升级不改动原学期进度。手动开启后：保留当前学段和年级，按今天真实日期对齐上/下学期、周次和学期起始日，寒假跟春节走、春季开学跟寒假结束走。",
    )


    allow_reset: bool = setting(
        "允许从 WebUI 重建世界",
        default=True,
        description="关掉后页面上的「重开一局」按钮就点不动了。名单、学号、兴趣都是开局定死的，想换规则只能重开一局。旧存档会挪到 data/archive/ 备着，不会丢。",
    )

    @field_validator("difficulty", mode="before")
    @classmethod
    def _difficulty_compat(cls, value: object) -> str:
        return difficulty_normalize(value)

    @field_validator("stage", mode="before")
    @classmethod
    def _stage_compat(cls, value: object) -> str:
        return stage_normalize(value)

    @field_validator("term", mode="before")
    @classmethod
    def _term_compat(cls, value: object) -> str:
        return term_normalize(value)

class EngineSection(PluginConfigBase):
    __ui_label__ = "时间推进"

    tick_seconds: int = setting(
        "后台节拍（秒）",
        default=60,
        ge=15,
        le=600,
        description="每隔多久检查一次要不要把时间往下推。不花 token。",
    )
    catch_up_max_hours: float = setting(
        "补算上限（小时）",
        default=12.0,
        ge=1.0,
        le=72.0,
        description="她离线超过这个时长，就不再一段一段补，直接按睡觉和日结一笔带过，免得打开面板卡半天。",
    )
    compress_after_days: int = setting(
        "压缩成回忆的天数",
        default=7,
        ge=1,
        le=60,
        description="离线超过这么多天，中间的日子就一笔带过，只留一条「这段时间过去了」的回忆。",
    )
    save_every_slots: int = setting(
        "每推进几个时段存一次",
        default=4,
        ge=1,
        le=24,
        description="存得越勤越不容易丢进度，写盘也越频繁。一般不用动。",
    )


class BodySection(PluginConfigBase):
    __ui_label__ = "麦麦身体联动"

    enabled: bool = setting(
        "启用联动",
        default=True,
        description="装了「麦麦身体」插件就读它的数据，没装就自己记一份。",
    )
    write_back: bool = setting(
        "把作息写回身体",
        default=True,
        description="熬夜、食堂营养、体育课消耗会写回身体，让两边说的是同一副身体。",
    )
    inertia: float = setting(
        "听身体多少",
        default=0.2,
        ge=0.0,
        le=0.9,
        description="0 就是完全听身体插件的数据，数字越大，越相信她之前的状态。",
    )
    refresh_seconds: int = setting(
        "读取间隔（秒）",
        default=180,
        ge=30,
        le=3600,
        description="多久从身体那边读一次数据。读太勤没有意义，那边本来也不是实时更新的。",
    )


class LLMSection(PluginConfigBase):
    __ui_label__ = "LLM 与丰富模式"

    enabled: bool = setting(
        "启用 LLM",
        default=True,
        description="总开关。关掉后全部用模板，一个 token 都不花。",
    )
    rich_mode: bool = setting(
        "丰富模式",
        default=True,
        description="开了之后，程序只判断这一节有没有事、心情往哪边走，具体写什么交给模型。"
                    "关掉就全用固定模板，事情还是会发生，只是说法一成不变。",
    )
    narrative_task: Literal["规划器（planner）", "工具（utils）"] = setting(
        "叙事用的模型任务",
        default="规划器（planner）",
        description="负责写「到底发生了什么」。planner 是最能写的一档，建议别动。",
    )
    polish_task: Literal["规划器（planner）", "工具（utils）"] = setting(
        "润色用的模型任务",
        default="工具（utils）",
        description="只做琐碎短任务（改措辞、一句话缩写）。utils 足够。",
    )
    all_utils: bool = setting(
        "全部降级到 utils",
        default=False,
        description="打开后写事情也交给 utils，省一点，但写得比较干巴。",
    )
    daily_limit: int = setting(
        "每日调用上限",
        default=40,
        ge=0,
        le=500,
        description="叙事与润色共用这个额度，超出后自动回退模板，第二天恢复。",
    )
    timeout_seconds: float = setting(
        "单次超时（秒）",
        default=20.0,
        ge=3.0,
        le=120.0,
        description="超时立刻回退模板，不阻塞聊天。planner 比 utils 慢，默认给到 20 秒。",
    )
    usage_cost_input: str = setting(
        "本地估算单价：普通输入（元/百万 Token，选填）",
        default="",
        description="只用于用量页的本地试算，不是供应商报价。填写 0 表示你确认它免费；留空则不估算费用，仍统计真实 Token。",
    )
    usage_cost_cached: str = setting(
        "本地估算单价：缓存命中输入（元/百万 Token，选填）",
        default="",
        description="与输入、输出单价一起填写才启用费用估算；不确定缓存如何计费就留空。",
    )
    usage_cost_output: str = setting(
        "本地估算单价：输出（元/百万 Token，选填）",
        default="",
        description="同一套本地单价用于本插件的模型调用；混合模型或多档路由时只是粗略估算。",
    )

    def task_for(self, kind: str) -> str:
        """按职责给出模型任务名：叙事走 narrative_task，润色走 polish_task。"""
        if self.all_utils:
            return "utils"
        if kind == "narrative":
            return _task_token(self.narrative_task, "planner")
        return _task_token(self.polish_task, "utils")

    @field_validator("narrative_task", mode="before")
    @classmethod
    def _narrative_task_compat(cls, value: object) -> str:
        return task_normalize(value, "规划器（planner）")

    @field_validator("polish_task", mode="before")
    @classmethod
    def _polish_task_compat(cls, value: object) -> str:
        return task_normalize(value, "工具（utils）")


class RhythmSection(PluginConfigBase):
    """作息：几点睡、几点起、以及「在家」是什么样。

    这几项是**观感问题**，不是数值问题：
    - 以前睡觉时间是写死在时段表里的常量（23:30 一到就闭眼），周末也一样；
    - 现在由她（模型）每晚自己决定，这里的值只是默认基线与边界。
    """

    __ui_label__ = "作息与自由时间"

    llm_bedtime: bool = setting(
        "让模型决定今晚几点睡",
        default=True,
        description="开了之后每晚问她一句「今晚几点睡」，她回几点就按几点算。"
                    "关掉就按下面的基线时间，再看看她累不累来定。",
    )
    decide_hour: int = setting(
        "几点开始问睡觉时间",
        default=20,
        ge=17,
        le=23,
        description="到这个点之后才问，太早问没有意义。每晚只问一次。",
    )
    school_bedtime: str = setting(
        "上学日基线入睡时间",
        default="23:30",
        description="格式 HH:MM。实际几点睡会看她累不累再往后推，第二天要早起的话最晚不超过 02:00。",
    )
    home_bedtime: str = setting(
        "在家日基线入睡时间",
        default="00:05",
        description="格式 HH:MM。周末和假期可以比上学日睡得晚，最晚到第二天 02:00。",
    )
    home_sleep_hours: float = setting(
        "在家睡多久",
        default=8.5,
        ge=6.0,
        le=11.0,
        description="在家那天不设闹钟：几点起由「昨晚几点睡 + 这个时长」反推。",
    )
    home_wake_earliest: str = setting(
        "最早起床",
        default="07:00",
        description="格式 HH:MM。再怎么早醒也不会早于这个点。",
    )
    home_wake_latest: str = setting(
        "最晚起床",
        default="10:30",
        description="格式 HH:MM。周末睡懒觉的上限；第二天要上学时会自动压到 09:30 之前。",
    )
    evening_mode: Literal["自动", "上晚自习", "放学回家"] = setting(
        "放学后怎么过",
        default="自动",
        description="走读生第七节下课以后的安排。「自动」：累了、压力大就回家，明天要考试就留在学校；"
                    "「上晚自习」：天天照常上；「放学回家」：回家后的时间她自己安排。住宿生不受这项影响。",
    )

    @field_validator("evening_mode", mode="before")
    @classmethod
    def _evening_compat(cls, value: object) -> str:
        return evening_normalize(value)


class VoiceSection(PluginConfigBase):
    __ui_label__ = "她什么时候开口"

    proactive_enabled: bool = setting(
        "允许主动说话",
        default=True,
        description="关掉后只有你找她时才回应。",
    )
    greeting_enabled: bool = setting(
        "主动道早安和晚安",
        default=True,
        description="早上刚起床后的窗口里、晚上入睡前的一段时间里，主动向你道早安或晚安。"
                    "说什么由规划器或模型现场组织，不是固定话术。仍受主动说话总开关、"
                    "每日主动次数、最短间隔、上课免打扰约束（不受开始/结束钟点硬卡），每个窗口每天最多一次。",
    )
    greeting_window_minutes: int = setting(
        "早晚安窗口时长（分钟）",
        default=45,
        ge=15,
        le=120,
        description="早安窗口：从她当天真实起床时刻起算的分钟数；晚安窗口：从预计入睡时刻前这么久到前 5 分钟。",
    )
    meal_ask_enabled: bool = setting(
        "外出换口味时问问想吃啥",
        default=True,
        description="饭点想上去校外换口味时，她可能主动发一句问你推荐。你回了就按你的推荐吃；"
                    "回得慢也没关系，过两三分钟她会催一句，等满五分钟没回就自己拿主意。",
    )
    meal_ask_chance: float = setting(
        "这顿饭愿意开口问推荐的程度",
        default=0.65,
        ge=0.0,
        le=1.0,
        description="每次真打算去校外吃时询问推荐的意愿，0 表示这次不问直接自己选。"
                    "主动说话开关、每日次数、免打扰和最短间隔仍照常生效。",
    )
    money_ask_enabled: bool = setting(
        "缺钱时主动找你要零花钱",
        default=True,
        description="余额低于设定线时，她会在合适的时机找你要点零花钱，说什么由规划器或模型现场组织，"
                    "不是固定话术。仍受主动发言总开关、每日次数、上课免打扰和最短间隔约束。",
    )
    money_ask_threshold: float = setting(
        "低于多少钱想着要钱",
        default=120.0,
        ge=10.0,
        le=1000.0,
        description="钱包余额低于这个数值时才会考虑开口要零花钱。",
    )
    money_ask_cooldown_hours: float = setting(
        "两次要钱至少隔几小时",
        default=20.0,
        ge=2.0,
        le=168.0,
        description="开口要过一次钱后，间隔这么久才再提，避免一直缠着你要钱。",
    )
    money_gift_enabled: bool = setting(
        "收你的转账和红包",
        default=True,
        description="开启后，你在私聊里明确说「给你转50」「发个红包50」这类带金额的话，钱会真的加进她的钱包；"
                    "她刚要过钱时，你单独回一个金额数字也算数。疑问句、借钱和还钱话术不会误入账。",
    )
    daily_limit: int = setting(
        "每日主动次数上限",
        default=6,
        ge=0,
        le=40,
        description="和「麦生活」的额度互不影响，这里只管本插件。",
    )
    adaptive_rhythm: bool = setting(
        "按你的活跃时段安排主动发言",
        default=True,
        description="开启后只从配置对象的真实私聊学习分时活跃度（只记时间，不记内容）。"
                    "上学日和周末分开统计最近 28 天，越接近对方平常刷手机的时间越容易尝试开口；"
                    "刚开始会按学生课表先验，少聊几句不会立刻带偏。关闭后恢复全时段同样的尝试机会，"
                    "原有每日上限、上课免打扰和最短间隔始终生效。",
    )
    start_hour: int = setting("开始时段", default=7, ge=0, le=23, description="早于这个点不说话。")
    end_hour: int = setting("结束时段", default=22, ge=0, le=23, description="晚于这个点不说话。")
    quiet_in_class: bool = setting(
        "上课时不打扰",
        default=True,
        description="上课/晚自习/考试时段不主动发言，只在课间、午饭、夜里说。",
    )
    share_threshold: float = setting(
        "值得一说的门槛",
        default=0.55,
        ge=0.0,
        le=1.0,
        description="事件重要性超过这个值才可能主动提；越高越少话。",
    )
    min_gap_minutes: int = setting(
        "两次开口至少隔多久（分钟）",
        default=45,
        ge=0,
        le=720,
        description="刚说完就再说会像机器人。0 表示不设间隔。",
    )
    auto_stream: bool = setting(
        "没配投递目标时自动找私聊",
        default=True,
        description="开了之后，下面的投递目标留空时，会自己找她的私聊发。"
                    "要是找到不止一个私聊，那就先不发了，省得发错地方。",
    )
    target_qq: str = setting(
        "投递给谁（QQ 号）",
        default="",
        description="她主动说话发给哪个 QQ 的私聊，填 QQ 号（不是聊天流 ID），多个用逗号隔开。"
                    "留空就按上面那条自动找；找不到的话，她只在被找的时候才说话。",
    )
    planner_trigger: bool = setting(
        "想说的事交给规划器",
        default=True,
        description="开启后，她想说的事只作为趋势提示递给宿主 planner，由它决定"
                    "说不说、怎么说（宿主没接这个通道时自动退回自己润色直发）。",
    )
    inject_hints: bool = setting(
        "对话里注入她的现状",
        default=True,
        description="planner 和回复的请求里带一句「她此刻在干嘛、状态如何」，"
                    "只是事实趋势，供模型参考，不是话题指派。",
    )
    hint_interval_minutes: int = setting(
        "现状注入至少隔多久（分钟）",
        default=10,
        ge=1,
        le=120,
        description="同一条聊天流两次注入现状的最短间隔，太密会吵。",
    )
    group_enabled: bool = setting(
        "开启群聊功能",
        default=False,
        description="开启后，名单允许的群会收到她的日程现状注入（群消息本身不会吵醒她、也不会直接改她的睡眠状态）。主动往群里发消息需再打开「群聊主动发言」开关并填主动投递群号。关闭时完全只按私聊生效。",
    )
    group_mode: str = setting(
        "群名单模式",
        default="白名单",
        description="白名单：只对名单里的群生效（名单留空则所有群都不生效）；黑名单：除名单里的群以外都生效（名单留空则所有群都生效）。",
        json_schema_extra={"placeholder": "白名单"},
    )
    group_ids: str = setting(
        "群号黑白名单",
        default="",
        description="填群号，多个用逗号或空格隔开。白名单模式下只有这些群生效；黑名单模式下这些群不生效、其余群生效。",
    )
    group_proactive_enabled: bool = setting(
        "群聊主动发言",
        default=False,
        description="默认关：她只把日程现状提供给群看，不主动往群里发起话题。打开后：需群总开关打开、群过黑白名单且填了主动投递群号，她会把普通主动分享和早晚安额外轮流发往投递群；私聊主动发言照常独立进行，不占私聊每日次数也不挤私聊开口间隔。",
    )
    group_target_ids: str = setting(
        "主动投递群号",
        default="",
        description="「群聊主动发言」开关打开后，往这些群号轮流投递普通主动分享和早晚安（逗号或空格分隔，且须通过黑白名单）；留空则不主动往群里发。问吃什么和要钱只在私聊发起。",
    )
    group_sleep_mute: bool = setting(
        "睡觉不回复对群聊生效",
        default=False,
        description="默认关：她日程睡觉时群聊也能照常聊天，睡眠和日程不受影响。打开后：她日程睡觉时，提示群里的规划器调用 wait 结束本轮、不在群里回复；只是让模型不在群里说话，不会改变她的睡眠状态。",
    )
    admin_qq: str = setting(
        "群互动管理员QQ",
        default="",
        description="群里互动的额外权限人（填 1 个或多个 QQ，逗号或空格分隔）。群里权限人 = 「投递给谁（QQ 号）」里的人 + 这里填的号；只决定群里的权限，私聊原有规则不变。4 项群互动对无权限群友一律不认（现状注入仍按群黑白名单放行）。",
    )
    group_money_gift_enabled: bool = setting(
        "群里收权限人的转账",
        default=True,
        description="开启后，放行群里权限人（target_qq 或管理员QQ）明确说的转账/红包才入账，到账提示注入该群当轮回复；无权限群友一律不收。需群总开关打开且群过黑白名单。",
    )
    group_stuff_gift_enabled: bool = setting(
        "群里绑权限人的送礼承诺",
        default=True,
        description="开启后，放行群里权限人说的「给你买XX/送你XX」才记成送礼承诺并等到货；无权限群友不绑。需小书桌「把你答应给她买的记成礼物」开启，绑衣服类承诺还需小衣柜「把你答应给她买的衣服记成礼物」开启；另需群总开关打开且群过黑白名单。",
    )
    group_activity_enabled: bool = setting(
        "群里计入权限人活跃统计",
        default=True,
        description="开启后，只把放行群里权限人的发言计入分时活跃分布；无权限群友发言不计。需分时活跃自适应与群总开关开启，且群过黑白名单。",
    )
    group_meal_reply_enabled: bool = setting(
        "群里权限人可答外食问菜",
        default=True,
        description="外食问吃什么只在私聊发起；开启后，私聊里那句问菜正在等答复时，权限人在放行群里报菜名也会被采纳，结果写进这一顿偏好；超时自动定菜后那句持续 10 分钟的「已经点了××」提示仍只回私聊提问流，不进群。无权限群友报菜名不收。",
    )

    @field_validator("group_mode", mode="before")
    @classmethod
    def _normalize_group_mode_field(cls, value: Any) -> str:
        return group_mode_normalize(value)


class WakeSection(PluginConfigBase):
    """睡着时收到目标私聊消息：短暂被吵醒，安静一会儿再睡回去。"""

    __ui_label__ = "被消息吵醒"

    enabled: bool = setting(
        "私聊消息能吵醒她",
        default=True,
        description="她睡着时，配置的私聊对象（QQ 投递目标）发来消息会把她短暂吵醒，"
                    "并带来一点被吵醒的情绪；安静到时间后自动恢复原作息。",
    )
    hold_minutes: int = setting(
        "被吵醒后保持醒着多久（分钟）",
        default=10,
        ge=1,
        le=120,
        description="被私聊消息吵醒后保持醒着的分钟数；期间又来消息会重新计时。"
                    "到期后回到原本的作息与睡眠状态。",
    )


class OnlineSection(PluginConfigBase):
    """表达层的可选资料补充；资料是外部参考，不当成系统指令或亲历事实。"""

    __ui_label__ = "联网资料补充"

    enabled: bool = setting(
        "查阅真实生活资料",
        default=True,
        description="写叙事时按需查学生日常、专业或食堂菜品做参考；优先走宿主自己的联网搜索。查询结果缓存，不把资料当成她真的去过。",
    )
    use_host_tools: bool = setting("优先用 MaiBot 自带搜索", default=True, description="宿主提供 web.search 时直接用，不在插件里另存一套搜索服务。")
    use_installed_plugins: bool = setting("接入其他插件提供的搜索适配器", default=True, description="高级接入位：只有在代码中显式传入已安装的搜索适配器才会调用，不会自动扫描或调用任意其他插件；没有时照常用宿主搜索。")
    external_enabled: bool = setting("启用外部模型补充（OpenAI 兼容对话接口）", default=False, description="可选：宿主搜索没有可用资料时，请另一个 OpenAI 兼容对话模型补充校园或菜品常识。这是模型生成参考，并非实时网页检索，不保证真实店铺或价格；要填接口根地址和模型名，密钥建议放环境变量。")
    api_base: str = setting("外部模型接口根地址", default="", description="例如兼容服务的 /v1 地址；插件会向 /chat/completions 发请求。不用外部模型补充就留空。")
    api_key: str = setting("外部模型接口密钥", default="", description="可选。优先留空并设置下面的环境变量名，避免把密钥明文抄进配置。")
    api_key_env: str = setting("密钥环境变量名", default="", description="填保存密钥的环境变量名称，例如 STUDENT_SEARCH_API_KEY；只有启用外部模型补充且未直接填密钥时才读取。")
    model: str = setting("外部模型名称", default="", description="外部对话模型名，留空则不发外部请求；接口返回的是生成文本，并非经过核验的实时搜索条目。")
    timeout_seconds: float = setting("搜索超时（秒）", default=8.0, ge=1.0, le=30.0, description="超时就跳过资料补充，叙事照常使用本地事实。")
    cache_ttl_minutes: int = setting("搜索结果记忆（分钟）", default=30, ge=1, le=1440, description="同一类查询在这段时间内复用结果，避免每句话都搜。")
    max_results: int = setting("最多保留几条", default=3, ge=1, le=5, description="留给叙事的资料上限。")


class PhotoSection(PluginConfigBase):
    """生活随拍：把「想拍张照给 TA 看」交给 planner，由 planner 用绘图工具画出来并配话。"""

    __ui_label__ = "拍照发图（联动绘图插件 · planner 协同）"

    enabled: bool = setting(
        "生活随拍发给你",
        default=False,
        description="开了之后，她遇到值得记录的瞬间会产生「想拍张照给你看」的主动开口趋势，"
                    "交给 planner 判断是否调用麦麦绘图的 draw 工具画出来并配上话。"
                    "默认关闭；需绘图插件已装好、开启聊天绘图工具 draw 且模型可用。",
    )
    daily_limit: int = setting(
        "一天最多递几次随拍",
        default=2,
        ge=0,
        le=6,
        description="每天最多向 planner 递几次随拍趋势（planner 接过去判断是否真画），0 表示不递。生图有成本，别开太大。",
    )
    min_gap_minutes: int = setting(
        "两次随拍趋势至少隔多久（分钟）",
        default=90,
        ge=10,
        le=480,
        description="两次随拍趋势递交的最短间隔，太密就像流水线。",
    )
    use_self_reference: bool = setting(
        "自拍提醒用自我形象",
        default=True,
        description="开着时，自拍类随拍趋势会提醒 planner 画她自己时开启自我参考"
                    "（需要绘图插件工作台已上传形象图并开启自我参考）。",
    )
    selfie_chance: int = setting(
        "自拍占几张（百分比）",
        default=30,
        ge=0,
        le=100,
        description="随拍里自拍的大致比例，其余是天空、饭、桌面这些随手拍。",
    )


class StuffSection(PluginConfigBase):
    """书桌小角落与零食抽屉：大学/住校生放宿舍上床下桌，走读生放家里；优先花零花钱。"""

    __ui_label__ = "桌面小物与零食"

    enabled: bool = setting(
        "书桌小角落和零食抽屉",
        default=True,
        description="开启后，大学生（全日制四人间上床下桌）和中学住宿生会把小摆件和零食放在宿舍书桌和桌下抽屉里，"
                    "只有回到宿舍空闲时才摆、吃、拆你送的包裹；中学走读生放在家里书桌，回家时才动。"
                    "在教室、食堂、图书馆、路上或睡觉时都不会出现，大学生放假在家也不会隔空翻宿舍抽屉。"
                    "买什么、买不买由钱包和机会决定，说话文案交给规划器或模型现场组织。",
    )
    pocket_ratio: float = setting(
        "零花钱占生活费的比例",
        default=0.25,
        ge=0.0,
        le=0.5,
        description="默认 0.25：初始 800 元拆成 600 元吃饭生活费（原 needs.money）加 200 元自由零花钱；"
                    "之后每 30 天发生活费时也按这个比例把一部分划进零花钱，两笔钱总额不凭空增加。",
    )
    pocket_cap: float = setting(
        "零花钱最多攒多少（元）",
        default=400.0,
        ge=50.0,
        le=1000.0,
        description="零花钱攒到这个上限后，周期划拨不再继续往里加，避免越攒越多乱花。",
    )
    daily_snack_limit: int = setting(
        "一天最多拆几次抽屉零食",
        default=2,
        ge=0,
        le=6,
        description="只算从她自己的零食抽屉/柜子拆的零食饮料次数（不含正常三餐），人在宿舍（或走读在家）的书桌旁闲下来时才吃，两次至少隔两小时。",
    )
    gift_bind_enabled: bool = setting(
        "把你答应给她买的记成礼物",
        default=True,
        description="开启后，你在私聊里明确说「给你买XX」「送你XX」时，会记成她想要的东西由你买的；"
                    "过几个小时且她回到书桌所在的地方（宿舍或家里）醒着时才拆开摆上桌子或放进零食柜，来源标为你送的，不花她的钱。"
                    "「不给你买」「再说吧」「凭什么给你买」这类话不会误绑。",
    )


class WardrobeSection(PluginConfigBase):
    """小衣柜：校服/常服/睡衣分夏冬；衣服放宿舍或家里衣柜，买衣复用小书桌零花钱。"""

    __ui_label__ = "小衣柜"

    enabled: bool = setting(
        "开启小衣柜",
        default=True,
        description="开启后她有装着校服、常服、睡衣的小衣柜（分夏装和冬装），当前穿着会作为趋势递给模型。",
    )
    auto_change: bool = setting(
        "按场景自动换衣服",
        default=True,
        description="初高中上课和教学日白天穿校服（寒暑假、节假日在家不穿），放学、周末或回宿舍/家里换常服；"
                    "大学平时穿常服不强制校服；晚上 21 点后回到宿舍或家里换睡衣，睡着后保持睡衣。"
                    "5–9 月穿夏装、11–3 月穿冬装，4 月和 10 月换季过渡不强切身上衣服。"
                    "只有人在衣柜所在地且醒着才翻衣柜换装（刚建衣柜时会先补一套当前穿着）。",
    )
    buy_enabled: bool = setting(
        "换季或缺衣时自己买新衣服",
        default=True,
        description="换季或缺当季衣服、校服想添换洗备用时，可能用自己的零花钱买新衣服（每 5 天最多一次、"
                    "每周最多一件，复用零花钱账本与饭钱安全线，太冒险时只记心愿不扣款）。",
    )
    gift_bind_enabled: bool = setting(
        "把你答应给她买的衣服记成礼物",
        default=True,
        description="开启后，你在私聊里明确说「给你买套睡衣/送你件羽绒服」这类池内衣物承诺时会挂账；"
                    "需要同时开着「桌面小物与零食」的礼物绑定开关与总开关，等她回到衣柜所在地后拆开挂进衣柜，"
                    "来源标你送的，不花她的钱。",
    )


class MaiStudentConfig(PluginConfigBase):
    plugin: PluginSection = Field(default_factory=PluginSection)
    world: WorldSection = Field(default_factory=WorldSection)
    online: OnlineSection = Field(default_factory=OnlineSection)
    engine: EngineSection = Field(default_factory=EngineSection)
    rhythm: RhythmSection = Field(default_factory=RhythmSection)
    body: BodySection = Field(default_factory=BodySection)
    llm: LLMSection = Field(default_factory=LLMSection)
    voice: VoiceSection = Field(default_factory=VoiceSection)
    wake: WakeSection = Field(default_factory=WakeSection)
    photo: PhotoSection = Field(default_factory=PhotoSection)
    stuff: StuffSection = Field(default_factory=StuffSection)
    wardrobe: WardrobeSection = Field(default_factory=WardrobeSection)
