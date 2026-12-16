# -*- coding: utf-8 -*-
"""插件配置与 WebUI 中文标签。

约定（与麦织一致）：每个配置节是一个 PluginConfigBase 子类，字段用 setting() 带上中文
label 与 hint，宿主据此自动生成配置页。config_version 与插件版本同步推进——改了本节
结构就要抬版本号，宿主会按新默认值做骨架迁移。
"""
from __future__ import annotations

from typing import Literal

from maibot_sdk import Field, PluginConfigBase

CONFIG_VERSION = "0.7.0"


def setting(label: str, **kwargs):
    """SDK 字段 + 中文显示名。hint 用 description，方便配置页直接解释。"""
    extra = kwargs.pop("json_schema_extra", {})
    return Field(
        json_schema_extra={"label": label, "hint": kwargs.get("description", ""), **extra},
        **kwargs,
    )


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
    difficulty: Literal["easy", "normal", "hard"] = setting(
        "难度",
        default="normal",
        description="简单：走读五天，没有早晚自习。普通：走读五天，有早自习和一节晚自习。困难：住宿六天，早自习加两节晚自习。",
        json_schema_extra={"choices": [
            {"value": "easy", "label": "简单（走读五天）"},
            {"value": "normal", "label": "普通（走读，有早自习）"},
            {"value": "hard", "label": "困难（住宿六天）"},
        ]},
    )
    grade: int = setting(
        "起始年级",
        default=1,
        ge=1,
        le=3,
        description="1 是高一，2 是高二，3 是高三。高三压力会大不少。",
        json_schema_extra={"choices": [
            {"value": 1, "label": "高一"}, {"value": 2, "label": "高二"}, {"value": 3, "label": "高三"},
        ]},
    )
    term: int = setting(
        "起始学期",
        default=1,
        ge=1,
        le=2,
        description="1 是上学期，2 是下学期。",
        json_schema_extra={"choices": [{"value": 1, "label": "上学期"}, {"value": 2, "label": "下学期"}]},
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
        description="按 YYYY-MM-DD 填。不填就自动用开学季里最近的那个周一。",
    )


    allow_reset: bool = setting(
        "允许从 WebUI 重建世界",
        default=True,
        description="关掉后页面上的「重开一局」按钮就点不动了。名单、学号、兴趣都是开局定死的，想换规则只能重开一局。旧存档会挪到 data/archive/ 备着，不会丢。",
    )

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
    narrative_task: str = setting(
        "叙事用的模型任务",
        default="planner",
        description="负责写「到底发生了什么」。planner 是最能写的一档，建议别动。",
    )
    polish_task: str = setting(
        "润色用的模型任务",
        default="utils",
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

    def task_for(self, kind: str) -> str:
        """按职责给出模型任务名：叙事走 narrative_task，润色走 polish_task。"""
        if self.all_utils:
            return "utils"
        if kind == "narrative":
            return str(self.narrative_task or "planner")
        return str(self.polish_task or "utils")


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
    evening_mode: Literal["auto", "school", "loose"] = setting(
        "放学后怎么过",
        default="auto",
        description="走读生第七节下课以后的安排。「她自己决定」：累了、压力大就回家，明天要考试就留在学校；"
                    "「按课表上晚自习」：天天照常上；「放学就回家」：回家后的时间她自己安排。住宿生不受这项影响。",
        json_schema_extra={"choices": [
            {"value": "auto", "label": "她自己决定（推荐）"},
            {"value": "school", "label": "按课表上晚自习"},
            {"value": "loose", "label": "放学就回家"},
        ]},
    )


class VoiceSection(PluginConfigBase):
    __ui_label__ = "她什么时候开口"

    proactive_enabled: bool = setting(
        "允许主动说话",
        default=True,
        description="关掉后只有你找她时才回应。",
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


class MaiStudentConfig(PluginConfigBase):
    plugin: PluginSection = Field(default_factory=PluginSection)
    world: WorldSection = Field(default_factory=WorldSection)
    engine: EngineSection = Field(default_factory=EngineSection)
    rhythm: RhythmSection = Field(default_factory=RhythmSection)
    body: BodySection = Field(default_factory=BodySection)
    llm: LLMSection = Field(default_factory=LLMSection)
    voice: VoiceSection = Field(default_factory=VoiceSection)
    wake: WakeSection = Field(default_factory=WakeSection)
