# -*- coding: utf-8 -*-
"""MaiBot 插件入口：把 SimWorld 接上宿主。

三件事必须做对，否则宿主直接不加载：
1. 模块级 `create_plugin()` 工厂（新版加载器优先用它）；
2. `on_load` / `on_unload` / `on_config_update` 三个生命周期全部覆写；
3. `config_model` 指向我们的配置模型。

推进模型：**没有宿主定时器**，自己在 on_load 里起一个 asyncio 任务，循环里
「推进 → 落地 → 偶尔说话」。取消不掉会让宿主重载卡死，所以 on_unload 必须
cancel 并 await。
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import random
import time
from contextlib import suppress
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from maibot_sdk import HookHandler, MaiBotPlugin
from maibot_sdk.types import ErrorPolicy, HookMode, HookOrder

from .config import MaiStudentConfig, difficulty_token, term_token
from .core import wake as wake_mod
from .core import stages as stages_mod
from .core.online_search import OnlineSearchClient, OnlineSearchConfig
from .core.persona_bridge import PersonaProfile, read_persona
from .core import persona_start
from .core import calendar as calendar_mod
from .core.writing_craft import WRITING_GUIDE
from .core.llm_usage import UsageLedger
from .core.models import LifeEvent, WorldState
from .core.rng import rng_for
from .core.store import append_event_log, clear_state, load_state, save_state
from .core.world import SimWorld
from .interfaces import trend
from .interfaces import drawing_bridge
from .interfaces.body_bridge import BodyBridge, NullBridge
from .interfaces.life_api import LifeAPI
from .interfaces.webui import WebUI
from .voice import activity as voice_activity
from .voice import targets as voice_targets
from .voice import greeting as greeting_mod
from .sim import meal_dialogue as meal_dialogue_mod
from .sim import money_flow as money_flow_mod
from .sim import stuff as stuff_mod
from .sim import wardrobe as wardrobe_mod

log = logging.getLogger(__name__)

BODY_PLUGIN_ID = "maibot-body-emulator"

# 只在插件自己的 replyer before_request → after_response → before_post_process
# 之间传递，用来确认这条回复属于当前这次插件主动发言。
_PROACTIVE_REPLY_FLAG = "_mai_student_proactive_task"
PENDING_TTL_SECONDS = 600.0


class _TrendEcho:
    """回复出来后补记账用的轻冲动替身（只带记账需要的字段）。"""

    def __init__(self, fact: str, why: str, kind: str = "") -> None:
        self.fact = fact
        self.why = why
        self.kind = kind


class MaiStudentPlugin(WebUI, LifeAPI, MaiBotPlugin):
    """日程插件本体。WebUI 是 mix-in，把 @API 方法挂到同一个实例上。"""

    config_model = MaiStudentConfig

    def __init__(self) -> None:
        super().__init__()
        self.world: Optional[SimWorld] = None
        self.bridge: Any = NullBridge()
        self._tasks: List[asyncio.Task] = []
        self._data_dir: Optional[Path] = None
        self._inventory: Any = None
        self._last_saved_slots: int = 0
        self._stop = False
        # 运行时计数（不落 state：额度本来就是「今天」的概念，重启重置可接受）
        self._said_today: int = 0
        self._said_day: str = ""
        self._llm_used_today: int = 0
        self._llm_day: str = ""
        self._body_last_read: Optional[datetime] = None
        self._last_save_day: str = ""
        # 主动说话走 planner 触发后，「她说了没有」要等回复出来才算数
        self._pending_trend: Optional[Dict[str, Any]] = None
        # 主动开口的尝试冷却与用户活跃度的落盘节流（只活在运行时）
        self._last_attempt_at: float = 0.0
        self._activity_saved_at: float = 0.0
        # 现状注入的节流与流白名单缓存
        self._hint_last: Dict[str, float] = {}
        # 注意：这里不能叫 _hint_streams，否则会遮蔽同名方法 _hint_streams()
        self._hint_streams_cache: Optional[List[str]] = None
        self._hint_streams_cache_at: float = 0.0
        # 群会话表缓存与群主动发言独立冷却/游标（群主动默认关；私聊间隔与账本完全独立）
        self._group_rows_cache: Optional[List[Dict[str, str]]] = None
        self._group_rows_cache_at: float = 0.0
        self._group_proactive_last_at: float = 0.0
        self._group_proactive_cursor: int = 0
        # 生活随拍：绘图插件可用性探测缓存与最近递出时间（账本落 state.evolution）
        self._photo_probe_done: bool = False
        self._photo_probe_ok: bool = False
        self._photo_probe_at: float = 0.0
        self._photo_last_at: float = 0.0
        # 人设与联网资料是表达层参考，不是硬规则；只在首次开局用来播种。
        self._persona: PersonaProfile = PersonaProfile()
        self._online: Optional[OnlineSearchClient] = None
        # 模型实际用量旁路账本。只记录调用元数据与宿主回传 usage，不含提示词或密钥。
        self._usage: Optional[UsageLedger] = None

    # ------------------------------------------------------------ WebUI 配置分页（麦织同款原生 tabs）
    _CONFIG_TABS = (
        ("basic", "基础设定", ("world",)),
        ("rhythm_sleep", "作息与睡觉", ("rhythm", "wake")),
        ("talk", "主动说话与要钱", ("voice_basic", "voice_greet_meal", "voice_money", "voice_channel")),
        ("desk_wardrobe", "小书桌与衣柜", ("stuff", "wardrobe")),
        ("link", "联动与扩展", ("body", "photo", "online_basic", "online_external")),
        ("advanced", "模型与高级", ("llm", "engine", "plugin")),
        ("group", "群聊功能", ("voice_group", "voice_group_perms")),
    )
    #: (分组 key, 原配置节 source, 标题, 短说明, 字段名元组或 None=全部字段, 默认折叠)
    _CONFIG_GROUPS = (
        ("world", "world", "世界设定（开局）", "学段、年级、难度与名字在开局时定；中途改难度会按规则重算校历。", None, False),
        ("rhythm", "rhythm", "作息与自由时间", "几点睡、几点起和在家节奏；这里填的是默认基线与边界，模型会在边界内决定。", None, False),
        ("wake", "wake", "被消息吵醒", "睡着时收到指定私聊消息短暂醒来，安静到点后自动睡回去。", None, False),
        ("voice_basic", "voice", "主动开口与节奏", "控制她主动找你的频率、时段和免打扰；说话额度按天计算。",
         ("proactive_enabled", "daily_limit", "adaptive_rhythm", "start_hour", "end_hour", "quiet_in_class", "share_threshold", "min_gap_minutes"), False),
        ("voice_greet_meal", "voice", "早晚安与外食问她吃什么", "道早安/晚安的窗口与开关，以及去校外吃时问你要吃什么。",
         ("greeting_enabled", "greeting_window_minutes", "meal_ask_enabled", "meal_ask_chance"), False),
        ("voice_money", "voice", "要钱与收转账", "缺钱开口的阈值与间隔，以及收到你的转账后入账。",
         ("money_ask_enabled", "money_ask_threshold", "money_ask_cooldown_hours", "money_gift_enabled"), False),
        ("voice_channel", "voice", "说话对象与提示注入", "只跟指定 QQ 说话、由 planner 触发开口，以及现状注入节流。",
         ("auto_stream", "target_qq", "planner_trigger", "inject_hints", "hint_interval_minutes"), False),
        ("voice_group", "voice", "群聊功能与名单（默认关闭）", "开启后名单内群收到她的日程现状注入；群消息永远不吵醒她。主动往群里说话需再开「群聊主动发言」并填主动投递群号。",
         ("group_enabled", "group_mode", "group_ids", "group_proactive_enabled", "group_target_ids", "group_sleep_mute"), False),
        ("voice_group_perms", "voice", "群聊互动权限（只认权限人）", "权限人 = target_qq 或群互动管理员QQ；4 项互动只认权限人，现状注入看群黑白名单。",
         ("admin_qq", "group_money_gift_enabled", "group_stuff_gift_enabled", "group_activity_enabled", "group_meal_reply_enabled"), False),
        ("stuff", "stuff", "小书桌、零食与零花钱", "桌角摆件、抽屉零食和零花钱账本；送礼绑定默认只认指定 QQ 私聊（群内需权限人且对应群开关开启）。", None, False),
        ("wardrobe", "wardrobe", "小衣柜（校服/常服/睡衣）", "三类衣服分夏冬；送礼收衣需要小书桌总开关和礼物开关一起开着。", None, False),
        ("body", "body", "麦麦身体联动", "与身体插件交换饥饿、作息、情绪等状态。", None, False),
        ("photo", "photo", "拍照发图（联动绘图）", "把随拍想法递给 planner，由 planner 调绘图插件画图并配话。", None, False),
        ("online_basic", "online", "联网资料补充", "默认走宿主搜索补一点语境资料；资料只是参考，不当亲历事实。",
         ("enabled", "use_host_tools", "use_installed_plugins", "timeout_seconds", "cache_ttl_minutes", "max_results"), False),
        ("online_external", "online", "外部接口（进阶）", "只有宿主搜索没命中且自己填了兼容接口时才用；平时不用管。",
         ("external_enabled", "api_base", "api_key", "api_key_env", "model"), True),
        ("llm", "llm", "LLM 与丰富模式", "模型任务分配、每日调用上限与 Token 单价估算。", None, False),
        ("engine", "engine", "时间推进", "后台推进节拍与离线补算上限，通常保持默认即可。", None, True),
        ("plugin", "plugin", "插件信息", "配置结构版本号随插件自动维护，不用手动改。", None, True),
    )

    @classmethod
    def build_config_schema(cls, **kwargs: Any) -> Dict[str, Any]:
        """生成标签页分页配置 Schema；分组只改展示，section["name"] 仍是原 TOML 节名。"""
        schema = super().build_config_schema(**kwargs)
        # 专业下拉保持底层 str（旧配置里手填的表外专业仍能正常通过校验，不触发 config_error），
        # 仅把 Schema 展示改成 select：「自动」+ 36 个内置专业（自动与空串同义，内部按人设/种子分配）。
        world_fields = schema.get("sections", {}).get("world", {}).get("fields", {})
        if isinstance(world_fields.get("major"), dict):
            world_fields["major"] = {
                **world_fields["major"],
                "type": "select",
                "ui_type": "select",
                "choices": ["自动", *stages_mod.MAJORS],
                "default": "自动",
                "placeholder": "自动（按人设或世界种子分配）",
            }
        voice_fields = schema.get("sections", {}).get("voice", {}).get("fields", {})
        if isinstance(voice_fields.get("group_mode"), dict):
            voice_fields["group_mode"] = {
                **voice_fields["group_mode"],
                "type": "select",
                "ui_type": "select",
                "choices": ["白名单", "黑名单"],
                "default": "白名单",
            }
        return cls._apply_config_tabs(schema)

    @classmethod
    def _apply_config_tabs(cls, schema: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(schema, dict) or not isinstance(schema.get("sections"), dict) or not schema["sections"]:
            return schema
        original = schema["sections"]
        built: Dict[str, Dict[str, Any]] = {}
        used_by_src: Dict[str, List[str]] = {}

        def _take(src: str, names: Any) -> Dict[str, Any]:
            fields_src = original[src]["fields"]
            already = used_by_src.setdefault(src, [])
            picked = ([k for k in fields_src if k not in already] if names is None
                      else [k for k in names if k in fields_src and k not in already])
            already.extend(picked)
            return {name: {**fields_src[name], "order": idx} for idx, name in enumerate(picked)}

        for key, src, title, desc, names, collapsed in cls._CONFIG_GROUPS:
            if src not in original or not isinstance(original[src].get("fields"), dict):
                continue
            fields = _take(src, names)
            if not fields:
                continue
            built[key] = {
                **original[src], "name": src, "title": title, "description": desc,
                "fields": fields, "collapsed": bool(collapsed), "order": len(built),
            }

        # 兜底：以后新加的字段/新配置节没进分组表时自动收进页内，绝不在设置界面里弄丢
        extra_keys: List[str] = []
        for src, sec in original.items():
            src_groups = [k for k, v in built.items() if v.get("name") == src]
            rest = [k for k in sec["fields"] if k not in used_by_src.get(src, [])]
            if not src_groups:
                key = src if src not in built else (src + "_full")
                built[key] = {**sec, "name": src, "order": len(built)}
                extra_keys.append(key)
            elif rest:
                fmap = built[src_groups[0]]["fields"]
                for k in rest:
                    fmap[k] = {**sec["fields"][k], "order": len(fmap)}

        tabs: List[Dict[str, Any]] = []
        for order, (tid, title, keys) in enumerate(cls._CONFIG_TABS):
            skeys = [k for k in keys if k in built]
            if skeys:
                tabs.append({"id": tid, "title": title, "sections": skeys, "order": order})
        # leftover_keys 必须包含上面未分进任何 tab 的新配置节（extra_keys），不能把它们预先算作已分配
        referenced = {skey for t in tabs for skey in t["sections"]}
        leftover_keys = [k for k in built if k not in referenced]
        if leftover_keys:
            if tabs:
                tabs[-1]["sections"].extend(leftover_keys)
            else:
                tabs.append({"id": "other", "title": "其他设置", "sections": leftover_keys, "order": 99})

        schema["sections"] = built
        schema["layout"] = {"type": "tabs", "tabs": tabs}
        return schema

    # ------------------------------------------------------------ 生命周期

    async def on_load(self) -> None:
        """加载：定数据目录 → 读档 → 建世界 → 探身体 → 起节拍。"""
        self._resolve_data_dir()
        self._reset_usage()
        await self._refresh_persona()
        self._ensure_world()
        self._reset_online()
        await self._probe_body()
        self._start_tasks()
        log.info("麦麦生活-可能是学生 已加载，数据目录 %s", self._data_dir)

    async def on_unload(self) -> None:
        """卸载：先停节拍再存盘。取消不掉会让宿主 5 秒后报 E_SHUTTING_DOWN。"""
        self._stop = True
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks = []
        await self._close_online()
        self._close_usage()
        self._save()
        log.info("麦麦生活-可能是学生 已卸载")

    async def on_config_update(self, scope: str, config_data: Dict[str, Any], version: str) -> None:
        """配置热更新：难度/种子变了就重建世界；其余只影响下一次推进。"""
        old = getattr(self.world.state.meta, "difficulty", None) if self.world else None
        new = difficulty_token(getattr(self.config.world, "difficulty", None))
        if old and new and old != new:
            log.warning("难度从 %s 改为 %s：保留进度，但校历与作息按新难度重算", old, new)
            if self.world is not None:
                self.world.state.meta.difficulty = str(new)
                self._save()
        await self._close_online()
        self._reset_online()
        self._reset_usage()
        # 随拍的探测缓存作废：装好/卸掉绘图插件、改联动开关后下一拍重新探测
        self._photo_probe_done = False
        self._photo_probe_ok = False
        self._photo_probe_at = 0.0
        # 群开关/黑白名单改了要立即生效，不等 5 分钟注入名单缓存
        self._hint_streams_cache = None
        self._hint_streams_cache_at = 0.0
        self._group_rows_cache = None
        self._group_rows_cache_at = 0.0
        self._sync_calendar_now(save=True)
        log.info("配置已更新（scope=%s version=%s）", scope, version)

    async def _refresh_persona(self) -> None:
        """读取当前宿主人设；授权不足或临时失败时用保守默认开局。"""
        try:
            profile = await read_persona(self, refresh=True)
            self._persona = profile if isinstance(profile, PersonaProfile) else PersonaProfile()
            log.info("人设来源：%s（可读：%s）", self._persona.source, self._persona.available)
        except Exception as exc:  # noqa: BLE001
            log.warning("读取人设失败，沿用现有开局设定：%s", exc)
            self._persona = PersonaProfile()

    def _online_settings(self) -> OnlineSearchConfig:
        raw = getattr(getattr(self, "config", None), "online", None)
        if isinstance(raw, OnlineSearchConfig):
            return raw
        if raw is None:
            return OnlineSearchConfig(enabled=False)
        if hasattr(raw, "model_dump"):
            data = raw.model_dump()
        elif hasattr(raw, "dict"):
            data = raw.dict()
        elif isinstance(raw, dict):
            data = raw
        else:
            data = {key: getattr(raw, key) for key in (
                "enabled", "use_host_tools", "use_installed_plugins", "external_enabled",
                "api_base", "api_key", "api_key_env", "model", "timeout_seconds",
                "cache_ttl_minutes", "max_results") if hasattr(raw, key)}
        if not isinstance(data, dict):
            data = {}
        ttl = data.pop("cache_ttl_minutes", 30)
        data["cache_ttl_seconds"] = float(ttl or 0) * 60.0
        return OnlineSearchConfig.from_mapping(data)

    def _reset_online(self) -> None:
        cfg = self._online_settings()
        self._online = OnlineSearchClient(cfg, plugin=self) if cfg.enabled else None

    async def _close_online(self) -> None:
        client = getattr(self, "_online", None)
        self._online = None
        if client is not None:
            with suppress(Exception):
                await client.aclose()

    def _local_price_table(self) -> Optional[Dict[str, Any]]:
        """把用户明确填写的三档单价冻结成账本价目；留空或填错就不估算。"""
        cfg = getattr(getattr(self, "config", None), "llm", None)
        raw = [getattr(cfg, name, "") for name in (
            "usage_cost_input", "usage_cost_cached", "usage_cost_output")]
        if not all(isinstance(value, str) and value.strip() for value in raw):
            return None
        try:
            rates = [Decimal(value.strip()) for value in raw]
            if any(not rate.is_finite() or rate < 0 for rate in rates):
                raise ValueError("单价须为非负有限数")
            shown = [format(rate.normalize(), "f") for rate in rates]
            return {
                "version": "本地估算-输入%s-缓存%s-输出%s" % tuple(shown),
                "currency": "CNY",
                "rules": [{"task": "*", "model": "*", "priority": 0,
                           "input_per_million": shown[0],
                           "cache_input_per_million": shown[1],
                           "output_per_million": shown[2]}],
            }
        except (InvalidOperation, ValueError) as exc:
            log.warning("本地 LLM 单价未启用（需三个非负数字）：%s", exc)
            return None

    def _close_usage(self) -> None:
        ledger = getattr(self, "_usage", None)
        self._usage = None
        if ledger is not None:
            with suppress(Exception):
                ledger.close()

    def _reset_usage(self) -> None:
        self._close_usage()
        if self._data_dir is None:
            return
        try:
            price_table = self._local_price_table()
            self._usage = UsageLedger(self._data_dir / "usage.sqlite3", price_table=price_table)
        except Exception as exc:  # noqa: BLE001
            self._usage = None
            log.warning("LLM 用量账本暂不可用，叙事照常运行：%s", exc)

    # ------------------------------------------------------------ 装配
    def _resolve_data_dir(self) -> None:
        """数据目录：优先用宿主给的 paths.data_dir，退不到就放插件目录下。"""
        base = ""
        try:
            paths = getattr(self.ctx, "paths", None)
            base = str(getattr(paths, "data_dir", "") or "")
        except Exception:  # noqa: BLE001
            base = ""
        if not base:
            here = Path(__file__).resolve().parent
            base = str(here / "data")
        path = Path(base)
        path.mkdir(parents=True, exist_ok=True)
        self._data_dir = path

    def _ensure_world(self) -> None:
        assert self._data_dir is not None
        state = load_state(self._data_dir)
        if state is None:
            state = self._new_state()
            log.info("首次运行：新建世界（种子 %s，难度 %s）", state.meta.seed, state.meta.difficulty)
        self.world = SimWorld(state, bridge=self.bridge, cfg=self.config)
        # 联动状态一变（接上/掉线）就刷新诊断文件，方便从 data_dir 直接看真值
        self.world.on_link_change = self._write_link_status
        self.world.ensure_roster()
        self._sync_calendar_now(save=True)

    def _sync_calendar_now(self, save: bool = False) -> bool:
        """把 [world].sync_calendar 应用到校历模块；开启时保留当前学段年级对齐真实日期。

        配置热重载时同步刷新 world/engine 持有的 cfg 引用（宿主只替换 self.config）。
        """
        enabled = bool(getattr(getattr(self.config, "world", None), "sync_calendar", False))
        calendar_mod.set_sync_calendar(enabled)
        changed = False
        if self.world is not None:
            self.world.cfg = self.config
            engine = getattr(self.world, "engine", None)
            if engine is not None:
                engine.cfg = self.config
            if enabled:
                changed = calendar_mod.sync_career_to_date(self.world.state, datetime.now().date())
                if changed and engine is not None:
                    try:
                        engine._week_cache.clear()
                    except Exception:  # noqa: BLE001
                        pass
            if save and changed:
                self._save()
        return changed

    async def reset_world(self, seed: int = 0) -> Dict[str, Any]:
        """重开一局：旧存档进 archive/，用新种子从零生成。

        为什么需要它：名单、学号、兴趣、宿舍有无都是**开局定死**的（这是刻意的，
        中途改会打乱关系记录）。想让新规则生效，只能重开。
        seed=0 表示换一个全新随机种子；给具体值则复现那一局。
        """
        if self._data_dir is None:
            return {"ok": False, "error": "数据目录还没准备好"}
        if not bool(getattr(self.config.world, "allow_reset", True)):
            return {"ok": False, "error": "配置里关掉了重建（world.allow_reset=false）"}
        old_seed = int(getattr(getattr(self.world, "state", None), "meta", object()).seed or 0)
        try:
            clear_state(self._data_dir)      # 挪到 archive/，不永久删除
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": "备份旧存档失败：%s" % exc}

        state = self._new_state(seed_override=int(seed or 0))
        self.world = SimWorld(state, bridge=self.bridge, cfg=self.config)
        self.world.on_link_change = self._write_link_status
        self.world.ensure_roster()
        self._sync_calendar_now(save=False)
        self.last_tick_result = None
        self._pending_trend = None
        self._last_attempt_at = 0.0
        self._activity_saved_at = 0.0
        meal_dialogue_mod.clear_runtime(state)
        self._save()
        self._write_link_status()
        log.info("世界已重建：旧种子 %s → 新种子 %s（旧档在 archive/）",
                 old_seed, state.meta.seed)
        return {"ok": True, "old_seed": old_seed, "seed": int(state.meta.seed),
                "difficulty": state.meta.difficulty,
                "npcs": len(getattr(state, "npcs", []) or []),
                "classmates": len(getattr(state, "klass", []) or [])}

    def _new_state(self, seed_override: int = 0) -> WorldState:
        """只用于首次开局：学段/专业/兴趣在这里按人设播一次，旧存档走 load_state。"""
        cfg = self.config.world
        now = datetime.now().replace(microsecond=0)
        seed = int(seed_override or 0)
        if seed <= 0:
            seed = int(getattr(cfg, "seed", 0) or 0)
        if seed <= 0:
            seed = int(now.timestamp()) % 2_000_000_000
        st = WorldState()
        st.meta.seed = seed
        st.meta.difficulty = difficulty_token(getattr(cfg, "difficulty", "普通") or "普通")
        st.meta.created_at = now.isoformat()
        st.meta.last_tick = now.isoformat()
        st.career.term = term_token(getattr(cfg, "term", "上学期"))
        profile = getattr(self, "_persona", None) or PersonaProfile()
        info = persona_start.apply_new_student(st, cfg, profile, seed=seed, now_iso=now.isoformat())
        self._last_start_info = info
        start = str(getattr(cfg, "semester_start", "") or "").strip()
        if start:
            st.career.semester_start = start
        else:
            # 没有指定学期起始日：取本周一，之后由 calendar 按真实日期滚动
            st.career.semester_start = (now.date() - timedelta(days=now.weekday())).isoformat()
        # 开启「学期与真实日期同步」：新开局按真实校历学期起点对齐（保留刚生成的学段年级）
        sync_on = bool(getattr(getattr(self, "config", None), "world", None)
                       and getattr(self.config.world, "sync_calendar", False))
        calendar_mod.set_sync_calendar(sync_on)
        if sync_on:
            calendar_mod.sync_career_to_date(st, now.date())
        st.vitae.ensure_all()
        return st

    async def _probe_body(self) -> None:
        """探测「麦麦身体」。没装就换成 NullBridge，功能降级但不报错。"""
        if not getattr(self.config.body, "enabled", True):
            self.bridge = NullBridge()
            log.info("身体联动已在配置中关闭，使用本地影子模型")
            return
        await self._dump_inventory()
        bridge = BodyBridge(self.ctx)
        try:
            ok = await bridge.probe()
        except Exception as exc:  # noqa: BLE001
            ok = False
            log.warning("探测麦麦身体失败：%s", exc)
        # 关键：探测失败**不**换成 NullBridge。
        # 实测我们比身体先加载，on_load 那一刻它还没注册公开接口，
        # 于是第一次探测必然失败；如果在这里就锁死成 NullBridge，
        # 之后身体就绪了也永远接不回来（日志会一直说「不在线」）。
        # 所以始终留着真桥，让它自己在后续轮次按 TTL 重试。
        self.bridge = bridge
        if self.world is not None:
            self.world.bridge = self.bridge
        self._write_link_status()
        if ok:
            read_api = getattr(bridge, "_read_api", "")
            log.info("麦麦身体 在线（读接口 %s）", read_api or "未知")
        else:
            # 把原因写进日志：光说「不在线」没法排查到底是没装还是探测方式不对
            log.info("麦麦身体 暂不可用（先用本地影子模型，之后每轮自动重试）；原因：%s",
                     getattr(bridge, "last_error", "") or "未返回")

    async def _dump_inventory(self) -> None:
        """问宿主要一份插件清单，写进 link.json。

        「未找到 API 提供方插件」这种错误，光看日志猜不出来到底注册成了什么 id；
        宿主自己的清单才是权威答案。失败也只是留空，不影响运行。
        """
        ctx = getattr(self, "ctx", None)
        comp = getattr(getattr(ctx, "component", None), "list_loaded_plugins", None)
        if not callable(comp):
            comp2 = getattr(ctx, "list_loaded_plugins", None)
            comp = comp2 if callable(comp2) else None
        if not callable(comp):
            self._inventory = {"error": "没有 component.list_loaded_plugins"}
            return
        try:
            listed = comp()
            if inspect.isawaitable(listed):
                listed = await listed
            items = []
            for item in listed or ():
                # 实测宿主返回的是**纯字符串**（插件 id 列表），不是对象；
                # 早期按对象解析得到一串空字段，白折腾。
                if isinstance(item, str):
                    items.append(item)
                    continue
                if isinstance(item, dict):
                    items.append({k: str(item.get(k)) for k in ("id", "name", "version")
                                  if item.get(k) is not None})
                else:
                    # 宿主返回的是对象，字段名不一定是 id/name：把原始结构也留一份，
                    # 否则「清单里都是空字符串」这种结果无从判断该改哪。
                    raw = {}
                    for key in ("id", "plugin_id", "manifest_id", "name", "display_name",
                                "version", "state", "status"):
                        val = getattr(item, key, None)
                        if val is not None:
                            raw[key] = str(val)
                    attrs = [a for a in dir(item) if not a.startswith("_")]
                    items.append({"raw": raw, "attrs": attrs[:24], "repr": repr(item)[:160]})
            self._inventory = items
        except Exception as exc:  # noqa: BLE001
            self._inventory = {"error": "%s: %s" % (type(exc).__name__, exc)}
        self._write_link_status()

    def _write_link_status(self) -> None:
        """把联动状态写到 data_dir/link.json。

        宿主日志行有长度上限，last_error 常被截断；排查「身体明明在跑却判不在线」
        需要一个不被截断的落点。这个文件只读无副作用，可以随时删。
        """
        if self._data_dir is None or self.bridge is None:
            return
        try:
            import json as _json
            payload = {
                "at": datetime.now().replace(microsecond=0).isoformat(),
                "available": bool(getattr(self.bridge, "available", False)),
                "read_api": str(getattr(self.bridge, "_read_api", "")),
                "last_error": str(getattr(self.bridge, "last_error", ""))[:600],
                "kind": type(self.bridge).__name__,
                "body_online": bool(getattr(self.world.hooks, "body_online", False))
                                if self.world is not None else None,
                "probe_notes": list(getattr(self.bridge, "_probe_notes", []) or [])[:9],
                "inventory": self._inventory,
            }
            (self._data_dir / "link.json").write_text(
                _json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:  # noqa: BLE001 - 诊断文件写不出来不影响主流程
            pass

    # ------------------------------------------------------------ 节拍

    def _start_tasks(self) -> None:
        if self._tasks or self._stop:
            return
        self._tasks.append(asyncio.create_task(self._tick_loop(), name="mai-student-tick"))

    async def _tick_loop(self) -> None:
        interval = max(15, int(getattr(self.config.engine, "tick_seconds", 60) or 60))
        # 启动后先等一拍，避免和宿主加载争资源
        with suppress(asyncio.CancelledError):
            await asyncio.sleep(min(5, interval))
            while not self._stop:
                try:
                    await self._tick_once()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - 定时任务不能因为一次异常就死掉
                    log.exception("推进出错，本轮跳过")
                await asyncio.sleep(interval)

    async def _tick_once(self) -> None:
        if self.world is None or not getattr(self.config.world, "enabled", True):
            return
        now = datetime.now().replace(microsecond=0)
        # 已经问出口的外食推荐：先等答复、按点催一次或到点自己定；这一小会儿不推进后面的格。
        if meal_dialogue_mod.pending(self.world.state) is not None:
            if await self._service_meal_wait(now):
                return
        result = self.world.tick(now, origin="tick", hold=self._hold_for_meal)
        # 引擎日结在本轮内发了几次 +1800 生活费（notes 记「生活费到账 xx 元」）；
        # 注意 day_no 在同一轮末尾已 advance_day +1，所以不能靠瞬时 day_no%30 判发钱日。
        allowance_grants = sum(1 for note in (getattr(result, "notes", None) or [])
                               if "生活费到账" in str(note))
        events = list(getattr(result, "events", []) or [])
        if events:
            try:
                append_event_log(self._data_dir, [e.to_dict() for e in events], at=now)
            except Exception:  # noqa: BLE001
                log.debug("事件日志写入失败", exc_info=True)

        flush = await self.world.flush(generate=self._llm_generate)
        for err in flush.get("errors", []):
            log.warning("本轮副作用有问题：%s", err)

        # 今晚几点睡：一晚问一次（默认 20:00 之后），问不到就用引擎给的默认值。
        # 放在 flush 之后：它只改「还没结算的那半晚」，不需要重新推进。
        try:
            picked = await self.world.ensure_bedtime(now, self._llm_generate)
            if picked.get("ok"):
                log.info("今晚的睡觉时间：%s（模型说 %s）",
                         picked.get("bedtime"), picked.get("raw"))
                self._save()
        except Exception:  # noqa: BLE001 - 决定睡觉时间失败不该影响推进
            log.debug("作息决策失败", exc_info=True)

        self._last_saved_slots += int(getattr(result, "slots_done", 0) or 0)
        every = max(1, int(getattr(self.config.engine, "save_every_slots", 4) or 4))
        # 跨日必存：否则「攒够 4 个时段」期间重启会丢掉一整天的账
        day_changed = self._last_save_day != now.date().isoformat()
        if self._last_saved_slots >= every or day_changed:
            self._save()
            self._last_saved_slots = 0
            self._last_save_day = now.date().isoformat()

        if getattr(self.world.engine, "_deferred_meal", None):
            if await self._offer_meal_choice(now):
                self._save()
                return
            # 这次没开口（意愿/门槛/没找到人）：同一时刻放行，照常自己决定这顿吃什么。
            result = self.world.tick(now, origin="tick", hold=None)
            allowance_grants += sum(1 for note in (getattr(result, "notes", None) or [])
                                    if "生活费到账" in str(note))
            later = list(getattr(result, "events", []) or [])
            events.extend(later)
            if later:
                try:
                    append_event_log(self._data_dir, [e.to_dict() for e in later], at=now)
                except Exception:  # noqa: BLE001
                    log.debug("事件日志写入失败", exc_info=True)
            self._last_saved_slots += int(getattr(result, "slots_done", 0) or 0)

        try:
            await self._maybe_group_greet(now)
        except Exception:  # noqa: BLE001
            log.debug("群早晚安本拍处理失败，已跳过", exc_info=True)
        if await self._maybe_greet(now):
            return
        try:
            await self._maybe_stuff(now, allowance_grants=allowance_grants)
        except Exception:  # noqa: BLE001 - 桌面小物/零食异常不影响说话与主推进
            log.debug("桌面小物与零食本拍处理失败，已跳过", exc_info=True)
        try:
            await self._maybe_wardrobe(now)
        except Exception:  # noqa: BLE001 - 小衣柜异常不影响说话与主推进
            log.debug("小衣柜本拍处理失败，已跳过", exc_info=True)
        await self._maybe_speak(now, events)
        try:
            await self._maybe_group_speak(now, events)
        except Exception:  # noqa: BLE001
            log.debug("群主动分享本拍处理失败，已跳过", exc_info=True)
        await self._maybe_ask_money(now)

    # ------------------------------------------------------------ 外食时商量一句

    def _hold_for_meal(self, day: Any, slot: Any) -> Optional[Dict[str, Any]]:
        """引擎到饭点时问一句：这顿本来可能去校外吃吗？只试算，不扣款、不写事件。"""
        if self.world is None or meal_dialogue_mod.pending(self.world.state) is not None:
            return None
        state = self.world.state
        day_s, slot_id = day.isoformat(), str(getattr(slot, "id", "") or "")
        if meal_dialogue_mod.is_handled(state, day_s, slot_id):
            return None
        evo = getattr(state, "evolution", None)
        early = evo.get("early_meal_slots") if isinstance(evo, dict) else None
        if isinstance(early, dict) and ("%s|%s" % (day_s, slot_id)) in early:
            return None
        try:
            try:
                from .sim import meals as meals_mod, campus_runtime as campus_mod
            except ImportError:  # pragma: no cover - 单测以插件目录为根
                from sim import meals as meals_mod, campus_runtime as campus_mod
            engine = self.world.engine
            stage = stages_mod.stage_of_state(state)
            difficulty = str(getattr(engine, "difficulty", "normal") or "normal")
            bounds = engine._bounds(day)
            at_home = campus_mod.meal_at_home(state, slot, stage=stage, difficulty=difficulty, bounds=bounds)
            # 抓起早餐边走边吃，不问“想去哪家店”；到了午晚饭再商量。
            if meals_mod.is_on_the_way_breakfast(slot):
                return None
            plan = meals_mod.plan_meal(state, slot, rng_for(state.meta.seed, day, getattr(slot, "id", ""), "event"), at_home=at_home)
            if str(plan.get("venue") or "") != "校外小店":
                return None
            return {"day": day_s, "slot_id": slot_id, "meal": str(plan.get("meal") or ""),
                    "dish": str(plan.get("name") or ""), "label": str(plan.get("label") or "这一顿"),
                    "price": float(plan.get("price") or 0.0), "at_home": bool(at_home)}
        except Exception:  # noqa: BLE001 - 只是能不能问一句的预判，出错就照常吃
            log.debug("外食预判失败，按原计划结算", exc_info=True)
            return None

    def _forget_meal_offer(self, meal_id: str) -> None:
        pending = getattr(self, "_pending_trend", None)
        if isinstance(pending, dict) and str(pending.get("meal_id") or "") == str(meal_id):
            self._pending_trend = None

    async def _service_meal_wait(self, now: datetime) -> bool:
        """返回 True 表示还在等；False 表示已经决定了，可以继续正常结算。"""
        if self.world is None:
            return False
        state = self.world.state
        row = meal_dialogue_mod.pending(state)
        if row is None:
            return False
        meal_id = str(row.get("id") or "")
        ts = now.timestamp()
        try:
            if row.get("decision"):
                outcome = "delegated" if row.get("decision") == "self" else "user_recommendation"
                meal_dialogue_mod.finish(state, meal_id, outcome)
                self._forget_meal_offer(meal_id)
                self._queue_immediate_meal_settlement(row)
                self._save()
                return False
            status = str(row.get("status") or "")
            if status in ("queued", "sending"):
                try:
                    waited = ts - float(row.get("queued_at") or row.get("created_at") or ts)
                except (TypeError, ValueError, OverflowError):
                    waited = 0.0
                if waited >= meal_dialogue_mod.CONFIRM_WAIT_SECONDS:
                    # planner 没接或还没说出来，不能把后面的生活一直扣在饭点。
                    meal_dialogue_mod.finish(state, meal_id, "offer_not_confirmed", now_ts=ts)
                    self._forget_meal_offer(meal_id)
                    self._queue_immediate_meal_settlement(row)
                    self._save()
                    return False
                return True
            if status == "asked":
                try:
                    due_at = float(row.get("deadline_at") or 0.0)
                except (TypeError, ValueError, OverflowError):
                    due_at = 0.0
                slot_end_ts = self._meal_slot_end_ts(row)
                nearly_over = slot_end_ts is not None and ts >= slot_end_ts - 360.0
                if ts >= due_at or nearly_over:
                    outcome = "slot_ending_self_choice" if nearly_over and ts < due_at else "waited_five_minutes_self_choice"
                    # 5 分钟没回自动结算：吃日程自动生成的食物（row["dish"]），提示里的 xxx 也是这道菜
                    meal_dialogue_mod.set_self_choice_preference(state, row, ts)
                    meal_dialogue_mod.finish(state, meal_id, outcome, now_ts=ts)
                    self._forget_meal_offer(meal_id)
                    self._queue_immediate_meal_settlement(row)
                    self._save()
                    return False
                if meal_dialogue_mod.due_nudge(row, ts):
                    stream_id = str(row.get("stream") or "")
                    if stream_id:
                        try:
                            text = await self._compose_meal_nudge(row)
                            if text:
                                await self.ctx.send.text(text, stream_id)
                                meal_dialogue_mod.mark_nudged(state, meal_id, ts)
                                self._save()
                        except Exception:  # noqa: BLE001 - 催一次失败不挡住到点自选
                            log.debug("外食提醒发送失败", exc_info=True)
                return True
            meal_dialogue_mod.finish(state, meal_id, "unknown_state")
            self._forget_meal_offer(meal_id)
            self._queue_immediate_meal_settlement(row)
            self._save()
            return False
        except Exception:  # noqa: BLE001 - 状态坏了也必须让这顿能继续
            log.exception("外食等待状态处理失败，放行本轮")
            return False

    def _queue_immediate_meal_settlement(self, row: Dict[str, Any]) -> None:
        """问推荐一结束就立刻把这顿结掉，不等 slot_end——这样日程记录和身体轮询都能拿到真吃的菜。"""
        engine = getattr(self.world, "engine", None)
        fn = getattr(engine, "queue_meal_settlement", None)
        if not callable(fn) or not isinstance(row, dict):
            return
        try:
            fn(str(row.get("day") or "")[:10], str(row.get("slot_id") or ""))
        except Exception:  # noqa: BLE001 - 入队失败时引擎仍会在正常时段末结算
            log.debug("外食立即结算入队失败", exc_info=True)

    def _meal_slot_end_ts(self, row: Dict[str, Any]) -> Optional[float]:
        engine = getattr(self.world, "engine", None)
        slots_fn = getattr(engine, "_slots", None)
        plan_fn = getattr(engine, "_plan_kind", None)
        bounds_fn = getattr(engine, "_bounds", None)
        if not (callable(slots_fn) and callable(plan_fn) and callable(bounds_fn)):
            return None
        try:
            from datetime import date as _date
            day = _date.fromisoformat(str(row.get("day") or "")[:10])
            slots = slots_fn(day, plan_fn(day), bounds_fn(day))
            sid = str(row.get("slot_id") or "")
            slot = next((s for s in slots if str(getattr(s, "id", "")) == sid), None)
            if slot is None:
                return None
            from datetime import time as _time
            end = datetime.combine(day, _time(0, 0)) + timedelta(minutes=int(getattr(slot, "end_min")))
            return end.timestamp()
        except Exception:  # noqa: BLE001 - 算不出来就不启用这条保护
            return None

    async def _compose_meal_nudge(self, row: Dict[str, Any]) -> str:
        """催问优先交给模型现编一句口语；模型没开或没说好才退回三句兜底文案。"""
        state = self.world.state
        fallback = meal_dialogue_mod.nudge_line(state, row)
        try:
            if not bool(getattr(getattr(self.config, "llm", None), "enabled", False)):
                return fallback
            from .voice import share as share_mod
        except (ImportError, AttributeError):  # noqa: BLE001
            try:
                from voice import share as share_mod
            except ImportError:
                return fallback
        try:
            n = getattr(state, "needs", None)
            hunger = float(getattr(n, "hunger", 0.6) or 0.6)
            meal_name = str(row.get("label") or row.get("meal") or "这一顿")
            fact = ("之前发消息问对方%s吃什么比较好，对方一直没回，已经等了一会儿，想顺口催他一下。"
                    % meal_name)
            why = "肚子有点饿了，不想一个人干等；语气自然点，像平时聊天随口催一句，别凶也别阴阳怪气。" if hunger < 0.45 else "想快点定下来这顿吃什么，语气随意自然一点。"
            impulse = share_mod.Impulse(kind="event", why=why, fact=fact)
            raw = await share_mod._call(
                lambda: self._llm_generate(share_mod.build_prompt(impulse, state), self.config.llm.task_for("polish")),
                float(getattr(self.config.llm, "timeout_seconds", 12.0) or 12.0),
            )
            data = share_mod.parse(raw)
            if data and data.get("send"):
                text = str(data.get("text") or "").strip()
                if 4 <= len(text) <= 60 and "\n" not in text and not meal_dialogue_mod.has_nonfood_word(text):
                    return text
        except Exception:  # noqa: BLE001 - 模型不可用就用兜底句
            log.debug("外食催问模型生成失败，退回兜底文案", exc_info=True)
        return fallback

    async def _offer_meal_choice(self, now: datetime) -> bool:
        """本来可能外食时，按意愿和原有主动发言门槛问一句推荐。True 表示已问/已递出。"""
        if self.world is None:
            return False
        deferred = getattr(self.world.engine, "_deferred_meal", None)
        if not isinstance(deferred, dict):
            return False
        state = self.world.state
        info = deferred.get("info") if isinstance(deferred.get("info"), dict) else {}
        day, slot_id = str(deferred.get("day") or ""), str(deferred.get("slot_id") or "")

        def skip(reason: str) -> bool:
            meal_dialogue_mod.mark_handled(state, day, slot_id, reason)
            self._save()
            return False

        cfg = self.config.voice
        if not getattr(cfg, "proactive_enabled", True):
            return skip("proactive_disabled")
        if not getattr(cfg, "meal_ask_enabled", True):
            return skip("meal_ask_disabled")
        try:
            try:
                from .voice import share as share_mod
            except ImportError:  # pragma: no cover
                from voice import share as share_mod
            blocked = share_mod.gate(state, cfg, now, slot_kind="meal",
                                     quiet_in_class=bool(getattr(cfg, "quiet_in_class", True)))
        except Exception:  # noqa: BLE001
            blocked = "gate_error"
        if blocked:
            return skip("gate:%s" % blocked)
        if not self._attempt_ready(now, cfg):
            return skip("not_this_moment")
        try:
            chance = float(getattr(cfg, "meal_ask_chance", 0.65))
        except (TypeError, ValueError, OverflowError):
            chance = 0.65
        if chance <= 0.0 or random.random() >= chance:
            return skip("not_this_time")
        targets = await self._private_speech_targets()
        if not targets:
            return skip("no_target")
        row = meal_dialogue_mod.create_pending(
            state, day=day, slot_id=slot_id, meal=str(info.get("meal") or ""),
            dish=str(info.get("dish") or ""), label=str(info.get("label") or "这一顿"),
            price=info.get("price", 0.0), now_ts=now.timestamp(), stream=targets[0], status="queued")
        meal_id = str(row["id"])
        fact, why = meal_dialogue_mod.build_invitation(state, row)
        try:
            impulse = share_mod.Impulse("event", why, fact)
        except Exception:  # noqa: BLE001
            meal_dialogue_mod.finish(state, meal_id, "invitation_error")
            self._save()
            return False
        self._last_attempt_at = now.timestamp()
        self._save()   # queued 状态先落盘：就算此刻进程退出，也不会永远停在问句上
        if bool(getattr(cfg, "planner_trigger", True)):
            if await self._trigger_planner_speech(targets, impulse, now):
                pending = self._pending_trend
                if isinstance(pending, dict):
                    pending["meal_id"] = meal_id
                    meal_dialogue_mod.mark_queued(
                        state, meal_id, now.timestamp(), stream=str(pending.get("stream") or targets[0]),
                        task_id=str(pending.get("task_id") or ""))
                self._save()
                return True
        try:
            text = await share_mod.decide(
                impulse, state, self._llm_generate,
                enabled=bool(getattr(self.config.llm, "enabled", True)),
                task_name=str(self.config.llm.task_for("polish")))
        except Exception:  # noqa: BLE001
            log.debug("外食邀请没生成出来", exc_info=True)
            text = None
        if not text:
            meal_dialogue_mod.finish(state, meal_id, "decided_not_to_ask")
            self._save()
            return False
        row["status"] = "sending"   # 发送前先标；进程若恰在此刻退出，queued_at 仍会兜住超时
        self._save()
        stream_id = str(targets[0])
        try:
            await self.ctx.send.text(text, stream_id)
        except Exception:  # noqa: BLE001
            log.warning("外食邀请没发出去，这顿自己定", exc_info=True)
            meal_dialogue_mod.finish(state, meal_id, "send_failed")
            self._save()
            return False
        meal_dialogue_mod.mark_asked(state, meal_id, now.timestamp())
        self._note_said(text, impulse, now)   # 真发出去才算一次主动发言，并落盘等待状态
        return True

    def _save(self) -> None:
        if self.world is None or self._data_dir is None:
            return
        try:
            save_state(self.world.state, self._data_dir)
        except Exception:  # noqa: BLE001
            log.exception("存档失败")

    # ------------------------------------------------------------ 说话

    async def _maybe_greet(self, now: datetime) -> bool:
        """早晚安问候：在真实起床/入睡窗口里主动道早安或晚安。

        - 文案不写死：首选递给 planner（走与分享一致的 proactive.trigger），
          宿主通道不在时才退回插件 LLM 现场写一句，模型也不接才用极短兜底词；
        - 早晚安按她真实作息锚点走，不受 start_hour/end_hour 硬卡（比如 06:50
          刚起床不用憋到 7 点），也不走 adaptive_rhythm 抽样（大清早用户没活跃
          不该把她想说早安的概率抽没）；
        - 睡着、上课免打扰、每日主动上限、最短间隔、总开关与 _attempt_ready 全部
          照常守；每个窗口每天最多一次，账本落盘在 state.evolution 里防重启重发。
        返回 True 表示这一轮已处理问候（已递 planner 或已走完直发尝试），调用方
        本轮不再跑普通主动说话，避免同一拍发两条。
        """
        if self.world is None or not getattr(getattr(self.config, "world", None), "enabled", True):
            return False
        cfg = self.config.voice
        if not bool(getattr(cfg, "proactive_enabled", True)) or not bool(getattr(cfg, "greeting_enabled", True)):
            return False
        state = self.world.state
        if meal_dialogue_mod.pending(state) is not None:
            return False

        now_view: Dict[str, Any] = {}
        try:
            snap = self.world.engine.snapshot(now) or {}
            now_view = dict(snap.get("now") or {})
            now_view["timeline"] = (snap.get("today") or {}).get("timeline")
        except Exception:  # noqa: BLE001
            now_view = {}
        slot_kind = str(now_view.get("kind") or "")

        bounds: Dict[str, Any] = {}
        try:
            today_bounds = self.world.engine._bounds(now.date()) or {}
            prev_bounds = {}
            if now.hour < 3:
                prev_bounds = self.world.engine._bounds(
                    now.date() - timedelta(days=1)) or {}
            bounds = greeting_mod.night_bounds(today_bounds, prev_bounds, now)
        except Exception:  # noqa: BLE001
            bounds = {}

        try:
            window = int(getattr(cfg, "greeting_window_minutes", 45) or 45)
            kind = greeting_mod.pick_kind(state, now, now_view, bounds, window)
        except Exception:  # noqa: BLE001
            return False
        if not kind:
            return False

        try:
            from .voice import share as share_mod
        except ImportError:  # pragma: no cover - 单测以插件目录为根
            from voice import share as share_mod
        try:
            blocked = share_mod.gate(
                state, cfg, now, slot_kind=slot_kind,
                quiet_in_class=bool(getattr(cfg, "quiet_in_class", True)),
                ignore_hours=True,
            )
        except Exception:  # noqa: BLE001
            return False
        if blocked or not self._attempt_ready(now, cfg):
            return False

        targets = await self._private_speech_targets()
        if not targets:
            return False

        impulse = greeting_mod.build_impulse(kind, now_view)
        lkey = greeting_mod.ledger_key(kind, now)
        self._last_attempt_at = now.timestamp()

        if bool(getattr(cfg, "planner_trigger", True)):
            try:
                if await self._trigger_planner_speech(targets, impulse, now):
                    greeting_mod.mark_done(state, kind, lkey)
                    self._save()
                    return True
            except Exception:  # noqa: BLE001
                log.debug("早晚安趋势递给 planner 失败，退回模型润色直发", exc_info=True)

        decided = True
        try:
            text = await share_mod.decide(
                impulse, state, self._llm_generate,
                enabled=bool(getattr(getattr(self.config, "llm", None), "enabled", True)),
                task_name=str(self.config.llm.task_for("polish")),
            )
        except Exception:  # noqa: BLE001
            text = ""
            decided = False
        if text:
            sent_streams: List[str] = []
            for stream_id in targets:
                try:
                    await self.ctx.send.text(text, stream_id)
                    sent_streams.append(stream_id)
                except Exception:  # noqa: BLE001
                    log.warning("早晚安发送失败（%s）", stream_id, exc_info=True)
            if sent_streams:
                self._note_said(text, impulse, now)
            else:
                decided = False
        # 发出去或模型明确判断不发才记账本；纯发送/调用异常不记账，靠 _last_attempt_at 冷却后再试
        if decided:
            greeting_mod.mark_done(state, kind, lkey)
            self._save()
        return True

    def _home_status(self, now: datetime) -> tuple:
        """(是否在她的收纳地且醒着, 位置, 生活状态 kind)。

        大学/中学住宿生的小物放在宿舍上床下桌（收纳地='宿舍'）；中学走读生放在家里（收纳地='家'）。
        人不在收纳地（如在教室、食堂、路上，或大学生放假回家但摆件零食留在宿舍）一律返回 False。
        方法名保留 _home_status 以兼容既有测试桩。
        """
        if self.world is None:
            return False, "", ""
        minute_key = int(now.timestamp() // 60)
        cached = getattr(self, "_stuff_home_cache", None)
        if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == minute_key:
            return cached[1]
        result = (False, "", "")
        try:
            from .interfaces.life_state import build_life_state
            data = build_life_state(self.world.state, now, self.config)
            cur = data.get("current") if isinstance(data, dict) else {}
            if isinstance(cur, dict):
                loc = str(cur.get("location") or "")
                life_kind = str(cur.get("kind") or "")
                place_kind = stuff_mod.desk_place_kind(self.world.state, self.config)
                target_loc = "宿舍" if place_kind == "dorm" else "家"
                result = (loc == target_loc and life_kind != "sleep", loc, life_kind)
        except Exception:  # noqa: BLE001 - 判不出位置就保守按不在收纳地处理，绝不把宿舍小物带去教室
            result = (False, "", "")
        self._stuff_home_cache = (minute_key, result)
        return result

    async def _stuff_eat(self, plan: Dict[str, Any], now: datetime, place_label: str = "家") -> bool:
        """吃零食先递给身体（精确英文 key）；身体确认收下了才扣库存，身体不在线才走本地降级。"""
        if self.world is None:
            return False
        state = self.world.state
        bridge = getattr(self, "bridge", None)
        online = False
        if bridge is not None and callable(getattr(bridge, "write", None)):
            avail = getattr(bridge, "available", None)
            online = bool(avail()) if callable(avail) else True
        if online:
            receipts = []
            try:
                receipts = await bridge.write([stuff_mod.bridge_action(plan, now)])
            except Exception:  # noqa: BLE001
                receipts = []
            r0 = receipts[0] if receipts and isinstance(receipts[0], dict) else {}
            ok = bool(r0.get("ok")) and r0.get("accepted") is not False
            if not ok:
                box = stuff_mod.ledger(state, create=False)
                if box is not None:
                    box["stats"]["last_eat_fail_at"] = now.replace(microsecond=0).isoformat()
                    self._save()
                log.debug("家里零食投喂身体未受理，本次不扣库存：%s", r0.get("error") or r0)
                return False
        # 身体收下了（或身体不在线的本地生活降级）才入账
        stuff_mod.commit_eat(state, plan, now, place_label=place_label)
        self._save()
        return True

    async def _maybe_stuff(self, now: datetime, allowance_grants: int = 0) -> None:
        """宿舍床位书桌/零食抽屉（或走读生家里书桌）的推进：零花钱划拨、过期清理、礼物到货、闲时买/吃。

        大学生/中学住宿生放在宿舍上床下桌，只有人真在宿舍且醒着才摆/吃/拆；
        中学走读生放在家里，只有人在家才动。人在教室/食堂/路上或大学生放假在家（东西留在宿舍）均不动。
        allowance_grants 是本轮引擎实际发放 1800 元生活费的次数（由 _tick_once 从 result.notes 统计）。
        """
        if self.world is None or not getattr(self.config.world, "enabled", True):
            return
        cfg_s = getattr(self.config, "stuff", None)
        if cfg_s is None or not getattr(cfg_s, "enabled", True):
            return
        state = self.world.state

        r_raw = getattr(cfg_s, "pocket_ratio", 0.25)
        ratio = float(0.25 if r_raw is None else r_raw)
        cap_raw = getattr(cfg_s, "pocket_cap", 400.0)
        cap = float(400.0 if cap_raw is None else cap_raw)
        lim_raw = getattr(cfg_s, "daily_snack_limit", 2)
        daily_limit = int(2 if lim_raw is None else lim_raw)

        changed = stuff_mod.maintenance(state, now, ratio, cap, allowance_grants=allowance_grants)
        if stuff_mod.drop_expired(state, now):
            changed = True
        if changed:
            self._save()

        at_spot, loc_now, life_kind = self._home_status(now)
        if not at_spot:
            return
        place_label = "宿舍" if loc_now == "宿舍" else "家"
        view = {}
        try:
            snap = self.world.engine.snapshot(now)
            view = snap.get("now", {}) if isinstance(snap, dict) else {}
        except Exception:  # noqa: BLE001
            view = {}
        slot_kind = str(view.get("kind") or life_kind or "free")
        if slot_kind in ("sleep", "class", "study", "exam"):
            return

        dirty = False
        if stuff_mod.expired_pending(state):
            dirty = stuff_mod.flush_expired_pending(state, now, place_label=place_label) or dirty

        # 你答应给她买的到了：回到宿舍/家里拆包摆上书桌或放进零食柜，标来源为你送的，不扣她的钱
        for pr in stuff_mod.due_promises(state, now):
            rng_g = random.Random(int(now.timestamp()) ^ len(pr.get("id") or ""))
            dirty = stuff_mod.commit_promise(state, pr, now, rng_g, place_label=place_label) or dirty
        if dirty:
            self._save()

        # 只在真闲下来（free/rest）时自己买、自己拆零食
        if slot_kind not in ("free", "rest"):
            return

        seed_val = int(getattr(getattr(state, "meta", None), "seed", 0) or 0)
        rng = random.Random((seed_val * 1000003) ^ int(now.timestamp() // 60))
        tick_s = getattr(getattr(self.config, "engine", None), "tick_seconds", 60)
        dt_min = max(1.0, float(tick_s or 60) / 60.0)

        # 1) 先考虑拆抽屉/柜子里的零食（库存有限、每天有限额，概率自然不高）
        if daily_limit > 0 and stuff_mod.pantry_total(state) > 0:
            hunger = float(getattr(state.needs, "hunger", 0.5) or 0.5)
            p_hour = 0.55 if hunger >= 0.55 else 0.22
            if rng.random() < min(1.0, p_hour * dt_min / 60.0):
                plan_e = stuff_mod.plan_eat(state, now, rng, daily_limit=daily_limit)
                if plan_e is not None:
                    await self._stuff_eat(plan_e, now, place_label=place_label)
                    return

        # 2) 零食柜快空了的补货（不是天天买，隔 3 天且库存少于 5 包才动念）
        plan_r = stuff_mod.plan_restock(state, now, rng)
        if plan_r is not None and rng.random() < min(1.0, 0.9 * dt_min / 60.0):
            quote = stuff_mod.quote_purchase(state, float(plan_r.get("price") or 0.0))
            if quote["level"] in ("safe", "tight"):
                stuff_mod.pay_for(state, quote)
                stuff_mod.commit_restock(state, plan_r, now, quote, place_label=place_label)
            else:
                s0 = plan_r["items"][0][0]
                stuff_mod.commit_caution(state, s0.name, s0.key, "snack", s0.price, quote, now)
            self._save()
            return

        # 3) 小摆件/小垃圾（3 天冷却、每周最多 2 次、满 5 件换旧收抽屉）
        tr = stuff_mod.plan_trinket(state, now, rng)
        if tr is not None and rng.random() < min(1.0, 0.7 * dt_min / 60.0):
            quote = stuff_mod.quote_purchase(state, tr.price)
            if quote["level"] in ("safe", "tight"):
                stuff_mod.pay_for(state, quote)
                stuff_mod.commit_trinket(state, tr, now, rng, quote=quote,
                                        used_meal_note=quote["use_meal"] > 0, place_label=place_label)
            else:
                stuff_mod.commit_caution(state, tr.name, tr.key, "trinket", tr.price, quote, now)
            self._save()

    async def _maybe_wardrobe(self, now: datetime) -> None:
        """小衣柜推进：惰性建柜、在收纳地醒着时按场景换季换装、换季/缺衣时用零花钱买新衣。

        你送的衣服礼物由 `_maybe_stuff` 里现有的 `due_promises` → `commit_promise` 统一拆开入柜
        （同一批到期礼物不拆成两处调，避免把非衣服礼物提前消费掉）。
        """
        if self.world is None or not getattr(getattr(self.config, "world", None), "enabled", True):
            return
        cfg_w = getattr(self.config, "wardrobe", None)
        if cfg_w is None or not getattr(cfg_w, "enabled", True):
            return
        state = self.world.state
        existed = wardrobe_mod.wardrobe(state, create=False) is not None
        box = wardrobe_mod.wardrobe(state, create=True, now=now)
        if box is None:
            return
        dirty = not existed

        at_spot, loc_now, life_kind = self._home_status(now)
        place_label = "宿舍" if loc_now == "宿舍" else "家"
        view = {}
        try:
            snap = self.world.engine.snapshot(now)
            view = snap.get("now", {}) if isinstance(snap, dict) else {}
        except Exception:  # noqa: BLE001
            view = {}
        slot_kind = str(view.get("kind") or life_kind or "free")

        if getattr(cfg_w, "auto_change", True) and slot_kind != "sleep":
            res = wardrobe_mod.sync_outfit(state, now, slot_kind=slot_kind,
                                           at_spot=at_spot, place_label=place_label)
            if res.get("changed"):
                dirty = True

        # 只有人在收纳地、醒着且真闲下来（free/rest），且小书桌零花钱账本开着时才自己下单买新衣服
        cfg_s = getattr(self.config, "stuff", None)
        stuff_on = bool(cfg_s is not None and getattr(cfg_s, "enabled", True))
        if (getattr(cfg_w, "buy_enabled", True) and stuff_on and at_spot
                and slot_kind in ("free", "rest")):
            seed_val = int(getattr(getattr(state, "meta", None), "seed", 0) or 0)
            rng = random.Random((seed_val * 1000003) ^ int(now.timestamp() // 60) ^ 0x57AD)
            tick_s = getattr(getattr(self.config, "engine", None), "tick_seconds", 60)
            dt_min = max(1.0, float(tick_s or 60) / 60.0)
            item = wardrobe_mod.plan_buy(state, now, rng)
            if item is not None and rng.random() < min(1.0, 0.6 * dt_min / 60.0):
                owned_keys = {str(r.get("key")) for r in (box.get("items") or []) if isinstance(r, dict)}
                if item.key in owned_keys:
                    # 扣款前再挡一次重复，绝不先付钱后发现买重
                    return
                quote = stuff_mod.quote_purchase(state, item.price)
                if quote["level"] in ("safe", "tight"):
                    stuff_mod.pay_for(state, quote)
                    ok_buy = wardrobe_mod.commit_buy(state, item, now, quote=quote,
                                                     used_meal_note=quote["use_meal"] > 0,
                                                     place_label=place_label)
                    if not ok_buy:
                        stuff_mod.refund_for(state, quote)
                    else:
                        dirty = True
                else:
                    if stuff_mod.commit_caution(state, item.name, item.key, "clothes", item.price, quote, now):
                        dirty = True
        if dirty:
            self._save()

    async def _maybe_speak(self, now: datetime, events: List[LifeEvent]) -> None:
        """她想说话的时候就说话。所有门槛都不过就沉默——沉默是正常的。

        这版的差别：想说的内容不再自己润色直发，而是作为**趋势**递给宿主
        planner（ctx.maisaka.proactive.trigger）——她此刻在干嘛、状态如何、
        刚发生什么，说不说、怎么说由 planner 判断；宿主没接这个通道时才
        退回自己润色直发。冲动来源不变（见 voice/share.candidates）。
        """
        cfg = self.config.voice
        if not getattr(cfg, "proactive_enabled", True):
            return
        if self.world is None:
            return

        now_view: Dict[str, Any] = {}
        try:
            now_view = self.world.engine.snapshot(now).get("now", {}) or {}
        except Exception:  # noqa: BLE001
            now_view = {}
        slot_kind = str((now_view or {}).get("kind") or "")

        try:
            from .voice import share as share_mod
        except ImportError:  # pragma: no cover - 单测以插件目录为根
            from voice import share as share_mod

        try:
            blocked = share_mod.gate(
                self.world.state, cfg, now, slot_kind=slot_kind,
                quiet_in_class=bool(getattr(cfg, "quiet_in_class", True)),
            )
        except Exception:  # noqa: BLE001 - 门槛算错就当被拦住，别乱说话
            log.debug("主动说话的门槛算错，本轮不说", exc_info=True)
            return
        if blocked:
            return
        if not self._attempt_ready(now, cfg):
            return

        threshold = float(getattr(cfg, "share_threshold", 0.55) or 0.55)
        try:
            impulses = share_mod.candidates(self.world.state, events,
                                            threshold=threshold, now=now)
        except Exception:  # noqa: BLE001
            log.debug("想说的话没算出来，本轮不说", exc_info=True)
            return
        # 桌面小物/抽屉零食只在她人在收纳地（宿舍/家里）时聊：不在场直接滤掉这类冲动
        try:
            at_home_now = self._home_status(now)[0]
        except Exception:  # noqa: BLE001
            at_home_now = False
        if not at_home_now and impulses:
            impulses = [i for i in impulses if getattr(i, "kind", "") != "stuff"]
        # 生活随拍（方案 B）：不自己发裸图，把「想拍张照给 TA 看」并进 planner 趋势候选。
        # 已走过上面 share_mod.gate（proactive_enabled / 作息 / 课堂免打扰 / 每日发言额度）。
        try:
            photo_impulse = await self._photo_impulse(now, events, threshold=threshold)
        except Exception:  # noqa: BLE001
            log.debug("随拍冲动没算出来，本轮只走普通分享", exc_info=True)
            photo_impulse = None
        if photo_impulse is not None:
            merged = False
            ptext = str(getattr(photo_impulse, "event_text", "") or "")
            impulses = list(impulses)
            for idx, existing in enumerate(impulses):
                ex_kind = str(getattr(existing, "kind", "") or "")
                ex_ref = str(getattr(existing, "ref_id", "") or "")
                p_ref = str(getattr(photo_impulse, "ref_id", "") or "")
                if ((ex_kind == "event" and ptext and ptext in str(getattr(existing, "fact", "") or ""))
                        or (ex_kind == "stuff" and p_ref and ex_ref == p_ref)):
                    # 同一件事别拆成两股互相打架的冲动：直接把它升级成「带随拍趋势」的那份
                    photo_impulse.weight = max(float(existing.weight), float(photo_impulse.weight)) + 0.02
                    impulses[idx] = photo_impulse
                    merged = True
                    break
            if not merged:
                impulses.append(photo_impulse)
            impulses.sort(key=lambda item: -float(item.weight))
        if not impulses:
            return

        targets = await self._private_speech_targets()
        if not targets:
            return

        impulse = impulses[0]

        # 是否开口的时机抽样：越接近对方平常活跃的小时，越可能尝试。
        # 先过原有硬门槛；抽样只决定「这一分钟要不要试着开口」，不扣额度。
        if bool(getattr(cfg, "adaptive_rhythm", True)):
            try:
                try:
                    tick_seconds = float(getattr(self.config.engine, "tick_seconds", 60) or 60)
                except (AttributeError, TypeError, ValueError, OverflowError):
                    tick_seconds = 60.0
                chance = voice_activity.probability_for_interval(
                    self.world.state, cfg, now, tick_seconds)
                if chance <= 0.0 or random.random() >= chance:
                    return
            except Exception:  # noqa: BLE001 - 调度算错就保持安静，避免变成高频重试
                log.debug("分时活跃度调度失败，本轮不尝试", exc_info=True)
                return
        self._last_attempt_at = now.timestamp()

        # 新路：递趋势给宿主 planner。她想说什么只作为现状提示，说不说、
        # 怎么说由 planner 判断。宿主没接这个通道时退回自己润色直发。
        if bool(getattr(cfg, "planner_trigger", True)):
            if await self._trigger_planner_speech(targets, impulse, now):
                self._note_offered_impulse(impulse, now)
                return

        # 随拍冲动只走 planner（由 planner 决定是否调 draw 工具画图并配话）：
        # planner 没接时绝不退回直发文字谎称「给你拍了张照」。
        if str(getattr(impulse, "kind", "") or "") == "photo":
            return

        try:
            text = await share_mod.decide(
                impulse, self.world.state, self._llm_generate,
                enabled=bool(getattr(self.config.llm, "enabled", True)),
                task_name=str(self.config.llm.task_for("polish")),
            )
        except Exception:  # noqa: BLE001 - 模型不接也不该让她闭嘴到下次
            log.debug("想说但没说出来", exc_info=True)
            return
        if not text:
            # share.decide 不抛异常：返回空串即模型明确判 send=false。小物/零食是「刚发生」的
            # 即时事实，模型不想说就翻篇标掉，别冷却 45 分钟后又拿出来磨一遍。
            if str(getattr(impulse, "kind", "") or "") == "stuff" and self.world is not None:
                stuff_mod.mark_talked(self.world.state, str(getattr(impulse, "ref_id", "") or ""))
                self._save()
            return

        sent_streams: List[str] = []
        for stream_id in targets:
            try:
                await self.ctx.send.text(text, stream_id)
                sent_streams.append(stream_id)
            except Exception:  # noqa: BLE001
                log.warning("发送失败（%s），本轮不说", stream_id, exc_info=True)
        if not sent_streams:
            return
        self._note_said(text, impulse, now)

    def _attempt_ready(self, now: datetime, cfg: Any) -> bool:
        """尝试级冷却：planner 还没确认时不重复递；递了没说出来也等间隔再试。"""
        pending = self._pending_trend
        if isinstance(pending, dict):
            try:
                waiting = now.timestamp() - float(pending.get("at") or 0.0)
            except (TypeError, ValueError, OverflowError):
                waiting = 601.0
            if waiting <= 600.0:
                return False
            self._pending_trend = None
        gap = int(getattr(cfg, "min_gap_minutes", 45) or 0)
        if gap > 0 and self._last_attempt_at > 0.0:
            try:
                since = (now.timestamp() - self._last_attempt_at) / 60.0
            except (TypeError, ValueError, OverflowError):
                since = 0.0
            if since < gap:
                return False
        return True

    def _note_said(self, text: str, impulse: Any, now: datetime) -> None:
        """记一次已经说出口的主动发言；只由发送成功或回复确认调用。"""
        try:
            from .core import intent as intent_mod
        except ImportError:  # pragma: no cover - 单测以插件目录为根
            from core import intent as intent_mod
        intent_mod.record_said(self.world.state, text,
                               str(getattr(impulse, "why", "") or ""),
                               now.replace(microsecond=0).isoformat(), now.date())
        if str(getattr(impulse, "kind", "") or "") == "wish":
            intent_mod.complete_social_wish(self.world.state, now.date(), note="说过了")
        if str(getattr(impulse, "kind", "") or "") == "thread":
            intent_mod.mark_thread_shared(
                self.world.state, str(getattr(impulse, "ref_id", "") or ""),
                str(getattr(impulse, "bucket", "") or "shared"), now.date())
        if str(getattr(impulse, "kind", "") or "") == "stuff" and self.world is not None:
            stuff_mod.mark_talked(self.world.state, str(getattr(impulse, "ref_id", "") or ""))
        self._said_today += 1
        self._save()

    def _note_offered_impulse(self, impulse: Any, now: datetime) -> None:
        """趋势已递交给 planner：记线程分享去重 / 随拍当日次数与间隔。"""
        kind = str(getattr(impulse, "kind", "") or "")
        if kind == "stuff" and self.world is not None:
            stuff_mod.mark_talked(self.world.state, str(getattr(impulse, "ref_id", "") or ""))
            self._save()
        if kind == "thread" and self.world is not None:
            try:
                from .core import intent as intent_mod
            except ImportError:  # pragma: no cover - 单测以插件目录为根
                from core import intent as intent_mod
            intent_mod.mark_thread_shared(
                self.world.state, str(getattr(impulse, "ref_id", "") or ""),
                str(getattr(impulse, "bucket", "") or "shared"), now.date())
            self._save()
        elif kind == "photo":
            # 周边小物随拍合并自 stuff 分享冲动：成功递给 planner 后把那条说话队列也销掉，不重复念叨
            if str(getattr(impulse, "ref_id", "") or "") and self.world is not None:
                stuff_mod.mark_talked(self.world.state, str(impulse.ref_id))
            self._note_photo_trend(impulse, now)

    async def _trigger_planner_speech(self, targets: List[str], impulse: Any,
                                      now: Optional[datetime] = None) -> bool:
        """把「她想说」递给宿主 planner（ctx.maisaka.proactive.trigger）。

        只递趋势不递结论：reason 是她的现状，不带任何「去聊×」的指令。
        触发不等于说出口：这里只登记待确认的趋势，不扣每日额度。等回复生成并
        进入发送阶段，由 reply.before_post_process 确认后记一次。尝试间隔由
        _last_attempt_at 单独约束，planner 不接或还没回复时不会每个节拍重复递。
        """
        if not targets or self.world is None:
            return False
        maisaka = getattr(self.ctx, "maisaka", None)
        trigger = getattr(getattr(maisaka, "proactive", None), "trigger", None)
        if not callable(trigger):
            return False
        kind = str(getattr(impulse, "kind", "") or "share")
        reason = trend.trigger_reason(getattr(impulse, "why", ""),
                                      getattr(impulse, "fact", ""))
        hint = str(getattr(impulse, "hint", "") or "").strip()
        if hint:
            reason = reason.rstrip("。") + "。" + hint
        if kind in ("photo", "stuff"):
            # 对宿主来说仍是「分享」意图；具体买了/吃了/只是想要没买的事实放在 reason 趋势里
            kind = "share"
        # 早晚安保留 kind="greeting"：宿主只要求 intent 非空，会把首行原样给 planner
        try:
            result = await trigger(
                stream_id=targets[0],
                intent=kind,
                reason=reason,
            )
        except Exception:  # noqa: BLE001 - 通道不在就退回老路径
            log.debug("proactive.trigger 没递出去，退回自己润色直发", exc_info=True)
            return False
        if isinstance(result, dict) and (result.get("success") is False
                                         or result.get("queued") is False):
            log.warning("proactive.trigger 没有排上轮次，退回自己润色直发：%s", result)
            return False
        attempted_at = now if now is not None else datetime.now()
        stream_id = targets[0]
        task_id = ""
        if isinstance(result, dict):
            stream_id = str(result.get("stream_id") or stream_id)
            task_id = str(result.get("task_id") or "")
        self._pending_trend = {
            "stream": stream_id,
            "task_id": task_id,
            "kind": str(getattr(impulse, "kind", "") or ""),
            "fact": str(getattr(impulse, "fact", "") or ""),
            "why": str(getattr(impulse, "why", "") or ""),
            "at": attempted_at.timestamp(),
        }
        log.info("趋势已递给 planner，等待回复确认（%s）",
                 str(getattr(impulse, "fact", "") or getattr(impulse, "why", ""))[:50])
        return True

    # ------------------------------------------------------------ 生活随拍（联动绘图插件 · 方案 B）

    def _photo_ledger(self) -> Dict[str, Any]:
        """随拍账本：挂在 state.evolution 上，随 _save 落盘，记录当天递出的随拍趋势次数与画面。"""
        evolution = getattr(self.world.state, "evolution", None)
        if not isinstance(evolution, dict):
            return {"date": "", "count": 0, "recent": []}
        ledger = evolution.get("photo_ledger")
        if not isinstance(ledger, dict):
            ledger = {"date": "", "count": 0, "recent": []}
            evolution["photo_ledger"] = ledger
        return ledger

    def _photo_planner_channel_ready(self) -> bool:
        """随拍依赖 planner 现场判断并调 draw 工具；planner 通道不在就不产生随拍冲动。"""
        voice_cfg = getattr(self.config, "voice", None)
        if not bool(getattr(voice_cfg, "planner_trigger", True)):
            return False
        maisaka = getattr(self.ctx, "maisaka", None)
        return callable(getattr(getattr(maisaka, "proactive", None), "trigger", None))

    async def _photo_impulse(self, now: datetime, events: List[LifeEvent],
                             threshold: float = 0.55) -> Any:
        """把「刚碰到值得记录的一角，想拍张照给 TA 看」做成一股 planner 趋势（不直发图）。

        只在 planner 通道可用时产生；同一天同一条画面不重复递；受 `[photo]` 每日上限和
        最小间隔约束（重启后从账本最近一行恢复间隔）。外层 `_maybe_speak` 已先过
        `voice.proactive_enabled` 和 `share.gate`。
        """
        try:
            from .voice import share as share_mod
        except ImportError:  # pragma: no cover - 单测以插件目录为根
            from voice import share as share_mod

        cfg = self.config.photo
        if not getattr(cfg, "enabled", False) or self.world is None:
            return None
        if not self._photo_planner_channel_ready():
            return None

        day = now.date().isoformat()
        ledger = self._photo_ledger()
        if str(ledger.get("date") or "") != day:
            ledger["date"] = day
            ledger["count"] = 0
        limit = max(0, int(getattr(cfg, "daily_limit", 2) or 0))
        if int(ledger.get("count") or 0) >= limit:
            return None

        recent = ledger.get("recent") if isinstance(ledger.get("recent"), list) else []
        last_at = self._photo_last_at
        if last_at <= 0.0:
            for row in reversed(recent):
                if not isinstance(row, dict):
                    continue
                try:
                    last_at = max(last_at, datetime.fromisoformat(str(row.get("at") or "")).timestamp())
                except (TypeError, ValueError, OverflowError):
                    continue
            self._photo_last_at = last_at
        gap_minutes = max(1, int(getattr(cfg, "min_gap_minutes", 90) or 90))
        if now.timestamp() - last_at < gap_minutes * 60:
            return None

        # 探测结果只短时缓存（可用 5 分钟、不可用 2 分钟）：避免开机时绘图插件还没就绪
        # 或用户后来才配好绘图平台/开关时，负结果被永久缓存、整局都不再重试。
        probe_at = float(getattr(self, "_photo_probe_at", 0.0) or 0.0)
        probe_ttl = 300.0 if self._photo_probe_ok else 120.0
        if not self._photo_probe_done or (probe_at > 0 and time.time() - probe_at > probe_ttl):
            self._photo_probe_ok = await drawing_bridge.available(self.ctx)
            self._photo_probe_done = True
            self._photo_probe_at = time.time()
            if not self._photo_probe_ok:
                log.info("绘图插件暂不可用、未配置模型或未开联动 API，生活随拍暂不递趋势（稍后自动重试探测）")
        if not self._photo_probe_ok:
            return None

        # 刚摆上书桌的 AI 周边（手办/吧唧/亚克力挂件）没有进引擎 tick 的 events 列表，
        # 在 stuff 的 recent 事件里；把它们转成统一事件对象排在前面，让随拍优先拍新周边特写。
        trinket_talk_map: Dict[str, str] = {}
        try:
            from types import SimpleNamespace as _SN
            extra_ev = []
            for tr_row in stuff_mod.recent_photo_trinkets(self.world.state, now):
                trinket_talk_map[tr_row["text"]] = str(tr_row.get("talk_id") or "")
                extra_ev.append(_SN(text=tr_row["text"], at=tr_row["at"],
                                    meta={"photo_trinket": tr_row["key"]}))
            picked = drawing_bridge.pick_photo_event(extra_ev + list(events or []))
        except Exception:  # noqa: BLE001 - 周边事件读取出问题退回普通随拍
            picked = picked
        if picked is None:
            return None
        kind, text = picked
        for row in recent:
            if (isinstance(row, dict) and str(row.get("at") or "")[:10] == day
                    and str(row.get("text") or "") == text):
                return None  # 同一件事今天已经递过一次随拍趋势，不再重复

        trinket_talk_id = ""
        if kind.startswith("trinket:"):
            spec = stuff_mod.TRINKET_BY_KEY.get(kind.split(":", 1)[1])
            scene_desc = stuff_mod.trinket_photo_prompt(spec) if spec is not None else ""
            if spec is None or not scene_desc:
                return None
            # 拍刚买的小周边就拍小物本身，不掷自拍骰子（避免 30% 变成她自拍、周边成了背景板）
            is_selfie = False
            trinket_talk_id = str(trinket_talk_map.get(text, "") or "")
        else:
            use_self = bool(getattr(cfg, "use_self_reference", True))
            selfie_chance = min(1.0, max(0.0, int(getattr(cfg, "selfie_chance", 30) or 0) / 100.0))
            scene_desc, is_selfie = drawing_bridge.build_prompt(
                kind, text, random.random(), selfie_chance if use_self else 0.0)
            is_selfie = bool(is_selfie and use_self)

        if kind.startswith("trinket:"):
            fact = "她刚把新的%s摆上书桌，想拍实物特写给你看看。画面特写描述：%s" % (spec.short, scene_desc)
            ref_hint = ("这张拍的是她桌上这件周边小物本身，不画她自己；如果她决定用图给 TA 看并调用 draw，"
                        "绘图 prompt 直接以本段「画面特写描述」里的文字为准（保留其中的外观特征、配色和商品材质细节，"
                        "不要只写商品名字，也不要改成别的造型或配色）")
        elif is_selfie:
            fact = "她想给 TA 拍一张自拍（她自己出镜），分享刚才发生的事：%s。画面感觉：%s" % (text, scene_desc)
            ref_hint = ("这张是自拍/她自己出镜，可在 draw 的 reference_options 参数里传 "
                        "{\"self_reference\": \"required\", \"material_sources\": []}"
                        "（self_reference 放在 reference_options 里，不要当 draw 顶层参数；需绘图插件已开启自我参考）")
        else:
            fact = "她想给 TA 拍张生活随手拍，分享刚才发生的事：%s。画面感觉：%s" % (text, scene_desc)
            ref_hint = "这张拍的是眼前景物或生活一角，不画她自己"
        hint = (
            "这是随拍分享趋势：如果她想把这一幕用图给 TA 看，可调用绘图插件的聊天工具 draw 把画面画出来"
            "（她会按工具 schema 写具体绘图 prompt），draw 工具投递后再自然配一句想说的话；%s。"
            "注意：只有 draw 真的调用/发出图了才算发了图；draw 不可用或她决定不画时，只聊这件事本身，"
            "绝不要声称「我刚拍了照」「给你发张图」。" % ref_hint
        )
        why_txt = ("刚把新买的%s摆上书桌，想拍给 TA 看看" % spec.short
                   if kind.startswith("trinket:") else "刚碰到挺有意思的一角，想拍下来给 TA 看看")
        return share_mod.Impulse(
            "photo", why_txt, fact,
            weight=max(float(threshold) + 0.08, 0.68 if kind.startswith("trinket:") else 0.64),
            valence=0.2, ref_id=trinket_talk_id, hint=hint, event_text=text)

    def _note_photo_trend(self, impulse: Any, now: datetime) -> None:
        """随拍趋势成功递给 planner 后记账：计入当日随拍次数与最小间隔（不重复扣）。"""
        day = now.date().isoformat()
        ledger = self._photo_ledger()
        if str(ledger.get("date") or "") != day:
            ledger["date"] = day
            ledger["count"] = 0
        ledger["count"] = int(ledger.get("count") or 0) + 1
        recent = ledger.get("recent") if isinstance(ledger.get("recent"), list) else []
        recent.append({
            "at": now.isoformat(),
            "status": "planner_trend",
            "text": str(getattr(impulse, "event_text", "") or "") or str(getattr(impulse, "fact", "") or "")[:120],
        })
        del recent[:-20]
        ledger["recent"] = recent
        self._photo_last_at = now.timestamp()
        self._save()

    # ------------------------------------------------------------ 现状注入

    def _group_cfg(self) -> tuple:
        voice = getattr(getattr(self, "config", None), "voice", None)
        return (
            bool(getattr(voice, "group_enabled", False)),
            getattr(voice, "group_mode", "白名单"),
            getattr(voice, "group_ids", ""),
        )

    def _group_filter(self, group_id: Any) -> bool:
        enabled, mode, raw_list = self._group_cfg()
        return voice_targets.group_allowed(group_id, enabled, mode, raw_list)

    async def _group_rows(self, *, allow_when_disabled: bool = False) -> List[Dict[str, str]]:
        """60 秒缓存的群会话表 [{stream_id, group_id}]；群开关关闭时默认不发起查询。"""
        if not self._group_cfg()[0] and not allow_when_disabled:
            return []
        now_ts = datetime.now().timestamp()
        cache = getattr(self, "_group_rows_cache", None)
        cached_at = float(getattr(self, "_group_rows_cache_at", 0.0) or 0.0)
        if cache is not None and now_ts - cached_at < 60:
            return cache
        rows = await voice_targets.fetch_group_streams(getattr(self, "ctx", None))
        self._group_rows_cache = rows
        self._group_rows_cache_at = now_ts
        return rows

    def _group_permission_qqs(self) -> set:
        """群里互动权限人 = target_qq ∪ admin_qq（仅用于群消息权限判定，不改私聊规则）。"""
        voice = getattr(self.config, "voice", None)
        tq = str(getattr(voice, "target_qq", "") or "")
        aq = str(getattr(voice, "admin_qq", "") or "")
        return set(voice_targets.parse_qqs(tq)) | set(voice_targets.parse_qqs(aq))

    def _group_sender_allowed(self, info: Dict[str, Any], msg: Dict[str, Any]) -> bool:
        """群里的收钱/回菜/绑礼物/活跃统计只认权限人；权限人集合为空则群里一律不认。"""
        qqs = self._group_permission_qqs()
        if not qqs:
            return False
        user_info = info.get("user_info") if isinstance(info.get("user_info"), dict) else {}
        sender = str(user_info.get("user_id") or msg.get("user_id") or "").strip()
        return bool(sender and sender in qqs)

    @staticmethod
    def _is_group_message(msg: Dict[str, Any], info: Dict[str, Any]) -> bool:
        chat_type = str(msg.get("chat_type") or info.get("chat_type") or "").strip().lower()
        return bool(info.get("group_info")) or chat_type == "group" or bool(voice_targets.group_id_from_message(msg))

    def _group_inbound_scope(self, msg: Dict[str, Any], info: Dict[str, Any], flag_name: str) -> Optional[str]:
        """群入站分流：非群消息返回 None（走原版私聊逻辑）；群消息被拒绝返回空串；放行则返回群 stream_id。"""
        if not self._is_group_message(msg, info):
            return None
        if not self._group_filter(voice_targets.group_id_from_message(msg)):
            return ""
        if not bool(getattr(getattr(self.config, "voice", None), flag_name, True)):
            return ""
        if not self._group_sender_allowed(info, msg):
            return ""
        stream_id = str(msg.get("session_id") or msg.get("stream_id") or "").strip()
        return stream_id or ""

    async def _group_sleep_mute_note(self, stream_id: str) -> str:
        """「睡觉不回复对群聊生效」打开、且当前为放行群流、她日程正在睡觉时，提示 planner 调 wait 结束本轮。
        只是让模型在群里不发言，绝不触碰 wake、睡眠分期或身体插件。"""
        try:
            if not self._group_cfg()[0]:
                return ""
            if not bool(getattr(getattr(self.config, "voice", None), "group_sleep_mute", False)):
                return ""
            if self.world is None or not self.world.is_sleeping(datetime.now()):
                return ""
            for row in await self._group_rows():
                if row.get("stream_id") == stream_id and row.get("group_id") and self._group_filter(row["group_id"]):
                    return ("【睡觉中】她此刻按作息正在睡觉，「睡觉不回复对群聊」已开启：本轮请不要调用 reply 回复群消息，"
                            "直接调用 wait 工具（不要填 seconds 参数）结束本轮思考、等待新消息。")
            return ""
        except Exception:  # noqa: BLE001
            return ""

    async def _hint_scope_allowed(self, stream_id: str, allowed: List[str],
                                  kwargs: Dict[str, Any]) -> bool:
        """现状注入守卫：群开关开时只认 allowed（_hint_streams 完整名单，空名单不放行）；关时群一律拒、私聊照旧。"""
        if not stream_id:
            return False
        if self._group_cfg()[0]:
            # 群开关开启时，allowed（_hint_streams）已是「私聊目标 ∪ 过黑白名单的群流」完整名单，
            # 直接按名单判定：群流反查失败或名单为空都不会漏进未放行会话，也不必每次重建群映射。
            explicit_gid = str(kwargs.get("group_id") or "").strip()
            if explicit_gid:
                return self._group_filter(explicit_gid) and stream_id in allowed
            return stream_id in allowed
        group_id = str(kwargs.get("group_id") or "").strip()
        chat_type = str(kwargs.get("chat_type") or "").strip().lower()
        if not group_id and not allowed:
            group_map = {row["stream_id"]: row["group_id"]
                         for row in await self._group_rows(allow_when_disabled=True)}
            group_id = group_map.get(stream_id, "")
        if group_id or chat_type == "group":
            return self._group_filter(group_id)
        return not allowed or stream_id in allowed

    @staticmethod
    def _rotate_targets(targets: List[str], cursor: int) -> tuple:
        """多目标（私聊+主动投递群）按轮换取本次首选；返回 (轮转后列表, 新游标)。单目标原样返回。"""
        items = list(targets)
        if len(items) <= 1:
            return items, cursor
        idx = int(cursor or 0) % len(items)
        return items[idx:] + items[:idx], int(cursor or 0) + 1

    async def _hint_streams(self) -> List[str]:
        """现状与入站互动共用的会话名单：私聊目标 +（群开关开时）所有过黑白名单的群流。"""
        now_ts = datetime.now().timestamp()
        if self._hint_streams_cache is not None and now_ts - self._hint_streams_cache_at < 300:
            return self._hint_streams_cache
        streams = list(await self._speech_targets())
        if self._group_cfg()[0]:
            for sid in voice_targets.allowed_group_streams_from_rows(
                    await self._group_rows(), *self._group_cfg()):
                if sid not in streams:
                    streams.append(sid)
        self._hint_streams_cache = streams
        self._hint_streams_cache_at = now_ts
        return streams

    def _trend_snapshot(self) -> tuple:
        """注入要用的四样：此刻时段 / needs / 今天最近一条事件 / 可选的家里手边小物行。"""
        if self.world is None:
            return {}, {}, []
        try:
            data = self.world.snapshot(datetime.now())
            view = dict(data.get("now", {}) or {})
            needs = data.get("needs", {}) or {}
            events = (data.get("today", {}) or {}).get("events") or []
            cfg_s = getattr(self.config, "stuff", None)
            if cfg_s is not None and getattr(cfg_s, "enabled", True):
                now_dt = datetime.now()
                at_spot, loc_now, _ = self._home_status(now_dt)
                note = stuff_mod.summary_text(
                    self.world.state, now_dt, at_home=at_spot,
                    slot_kind=str(view.get("kind") or ""),
                    place_label="宿舍" if loc_now == "宿舍" else "家")
                if note:
                    view["stuff_note"] = note
            cfg_w = getattr(self.config, "wardrobe", None)
            if cfg_w is not None and getattr(cfg_w, "enabled", True):
                wnote = wardrobe_mod.summary_text(
                    self.world.state, now_dt, slot_kind=str(view.get("kind") or ""))
                if wnote:
                    view["wardrobe_note"] = wnote
            return view, needs, events
        except Exception:  # noqa: BLE001 - 快照拿不到就不注入
            log.debug("现状快照失败，本轮不注入", exc_info=True)
            return {}, {}, []

    def _hint_throttled(self, stream_id: str) -> bool:
        interval = max(1, int(getattr(self.config.voice,
                                      "hint_interval_minutes", 10) or 10)) * 60
        last = float(self._hint_last.get(stream_id) or 0.0)
        now_ts = datetime.now().timestamp()
        if now_ts - last < interval:
            return True
        self._hint_last[stream_id] = now_ts
        return False

    @HookHandler(
        trend.HOOK_PLANNER,
        name="mai_student_trend_planner",
        description="把「她此刻在干嘛、状态如何」的趋势注入规划侧上下文",
        mode=HookMode.BLOCKING,
        order=HookOrder.LATE,
        error_policy=ErrorPolicy.SKIP,
    )
    async def inject_planner_trend(self, **kwargs: Any) -> Optional[Dict[str, Any]]:
        if self.world is None:
            return None
        stream_id = trend.describe_stream(**kwargs)
        if not stream_id:
            return None
        try:
            allowed = await self._hint_streams()
            if not await self._hint_scope_allowed(stream_id, allowed, kwargs):
                return None
            # 刚问吃什么但对方没回的事实不受 inject_hints 和普通 10 分钟趋势节流拦截，
            # 防止第二次触发时模型把上下文里自己的问句当成待答问题自己回答。
            now_ts = datetime.now().timestamp()
            pstate = getattr(self.world, "state", None)
            meal_note = meal_dialogue_mod.unanswered_note(pstate, now_ts, stream_id=stream_id) if pstate is not None else ""
            planner_text = ""
            if bool(getattr(self.config.voice, "inject_hints", True)) and not self._hint_throttled("planner:" + stream_id):
                view, needs, events = self._trend_snapshot()
                planner_text, _ = trend.trend_texts(view, needs, events)
                if planner_text:
                    planner_text = "\n".join(x for x in (self._student_role_note(), WRITING_GUIDE, planner_text) if x)
            if meal_note:
                planner_text = (planner_text + "\n" + meal_note) if planner_text else meal_note
            sleep_mute_note = await self._group_sleep_mute_note(stream_id)
            if sleep_mute_note:
                planner_text = (planner_text + "\n" + sleep_mute_note) if planner_text else sleep_mute_note
            if not planner_text:
                return None
            items, ok = trend.append_to_system(kwargs.get("items"), planner_text)
            if not ok:
                return None
            payload = dict(kwargs)  # 整体回传，绝不只回传白名单键
            payload["items"] = items
            return {"action": "continue", "modified_kwargs": payload}
        except Exception:  # noqa: BLE001 - 钩子异常不能打断主链
            log.debug("现状注入 planner 失败，本轮跳过", exc_info=True)
            return None

    @staticmethod
    def _hook_continue(payload: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if payload is None:
            return None
        return {"action": "continue", "modified_kwargs": payload}

    def _mark_proactive_replyer(self, kwargs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """给本轮 replyer 工具参数挂一个私有任务标记，后续回调原样带回。"""
        pending = getattr(self, "_pending_trend", None)
        if not isinstance(pending, dict):
            return None
        if str(kwargs.get("reply_message_id") or "").strip():
            return None
        stream_id = trend.describe_stream(**kwargs)
        if not stream_id or stream_id != str(pending.get("stream") or ""):
            return None
        if datetime.now().timestamp() - float(pending.get("at") or 0.0) > PENDING_TTL_SECONDS:
            return None
        raw_args = kwargs.get("reply_tool_args")
        reply_tool_args = dict(raw_args) if isinstance(raw_args, dict) else {}
        reply_tool_args[_PROACTIVE_REPLY_FLAG] = str(pending.get("task_id")
                                                     or pending.get("stream") or "")
        payload = dict(kwargs)
        payload["reply_tool_args"] = reply_tool_args
        return payload

    @HookHandler(
        trend.HOOK_REPLYER,
        name="mai_student_trend_replyer",
        description="把一句她现状的趋势摘要追加进回复要求",
        mode=HookMode.BLOCKING,
        order=HookOrder.LATE,
        error_policy=ErrorPolicy.SKIP,
    )
    async def inject_replyer_trend(self, **kwargs: Any) -> Optional[Dict[str, Any]]:
        payload: Optional[Dict[str, Any]] = None
        try:
            # 先挂标记：即使这次不注入现状（开关关闭/被节流/世界未就绪），
            # 回复回调也必须知道它是插件主动任务。
            payload = self._mark_proactive_replyer(kwargs)
            if self.world is None:
                return self._hook_continue(payload)
            stream_id = trend.describe_stream(**kwargs)
            if not stream_id:
                return self._hook_continue(payload)
            allowed = await self._hint_streams()
            if not await self._hint_scope_allowed(stream_id, allowed, kwargs):
                return self._hook_continue(payload)

            # 刚收到的转账到账事实：不受普通趋势开关/10 分钟节流影响，保证本轮回复能看到「钱真收到了」。
            now_ts = datetime.now().timestamp()
            state = getattr(self.world, "state", None)
            gift_text = money_flow_mod.gift_notice_text(state, now_ts, stream_id=stream_id) if state is not None else ""
            meal_note = meal_dialogue_mod.unanswered_note(state, now_ts, stream_id=stream_id) if state is not None else ""
            parts: List[str] = []
            if bool(getattr(self.config.voice, "inject_hints", True)) and not self._hint_throttled("replyer:" + stream_id):
                view, needs, events = self._trend_snapshot()
                _, replyer_text = trend.trend_texts(view, needs, events)
                if replyer_text:
                    parts.extend(x for x in (self._student_role_note(), WRITING_GUIDE, replyer_text) if x)
            if meal_note:
                parts.append(meal_note)
            if gift_text:
                parts.append(gift_text)
            if not parts:
                return self._hook_continue(payload)
            if payload is None:
                payload = dict(kwargs)  # 整体回传
            appended = trend.append_extra_prompt(payload, "\n".join(parts))
            if appended and gift_text and state is not None:
                money_flow_mod.mark_gift_notices_used(state, now_ts, stream_id=stream_id)
                self._save()
            return self._hook_continue(payload)
        except Exception:  # noqa: BLE001
            log.debug("现状注入 replyer 失败，本轮跳过", exc_info=True)
            return self._hook_continue(payload)

    @HookHandler(
        trend.HOOK_REPLYER_DONE,
        name="mai_student_trend_record",
        description="标记本轮主动回复已生成，等待发送前的最终确认",
        mode=HookMode.OBSERVE,
        error_policy=ErrorPolicy.SKIP,
    )
    async def record_after_reply(self, **kwargs: Any) -> None:
        pending = getattr(self, "_pending_trend", None)
        if not isinstance(pending, dict):
            return
        try:
            if str(kwargs.get("reply_message_id") or "").strip():
                return
            stream_id = trend.describe_stream(**kwargs)
            if stream_id and stream_id != str(pending.get("stream") or ""):
                return
            reply_tool_args = kwargs.get("reply_tool_args")
            if not isinstance(reply_tool_args, dict) or _PROACTIVE_REPLY_FLAG not in reply_tool_args:
                return
            sentinel = str(reply_tool_args.get(_PROACTIVE_REPLY_FLAG) or "")
            task_id = str(pending.get("task_id") or pending.get("stream") or "")
            if not sentinel or sentinel != task_id:
                return
            if datetime.now().timestamp() - float(pending.get("at") or 0.0) > PENDING_TTL_SECONDS:
                self._pending_trend = None
                return
            response = str(kwargs.get("response") or "").strip()
            if not response:
                return
            # after_response 还可能在改写/重试之前触发；只暂存正文，
            # 真正进入发送阶段由 before_post_process 记账。
            pending["ready_at"] = datetime.now().timestamp()
            pending["reply_text"] = response
        except Exception:  # noqa: BLE001
            log.debug("标记主动回复失败", exc_info=True)

    @HookHandler(
        "maisaka.reply.before_post_process",
        name="mai_student_proactive_record",
        description="主动回复生成成功并进入发送阶段时，记一次主动发言",
        mode=HookMode.OBSERVE,
        error_policy=ErrorPolicy.SKIP,
    )
    async def record_confirmed_proactive_reply(self, **kwargs: Any) -> None:
        pending = getattr(self, "_pending_trend", None)
        if not isinstance(pending, dict) or not pending.get("ready_at"):
            return
        try:
            if str(kwargs.get("reply_message_id") or "").strip():
                return
            if trend.describe_stream(**kwargs) != str(pending.get("stream") or ""):
                return
            now = datetime.now()
            if now.timestamp() - float(pending.get("at") or 0.0) > PENDING_TTL_SECONDS:
                self._pending_trend = None
                return
            response = str(kwargs.get("response") or "").strip()
            if not response:
                return
            self._pending_trend = None
            meal_id = str(pending.get("meal_id") or "")
            if meal_id and self.world is not None:
                # 此时才真正问出口：三分钟的催和五分钟的自选都从这条消息开始算。
                meal_dialogue_mod.mark_asked(self.world.state, meal_id, now.timestamp())
            self._note_said(response,
                            _TrendEcho(str(pending.get("fact") or ""),
                                       str(pending.get("why") or ""),
                                       str(pending.get("kind") or "")),
                            now)
        except Exception:  # noqa: BLE001
            log.debug("主动发言确认记账失败", exc_info=True)

    @HookHandler(
        "chat.receive.after_process",
        name="mai_student_activity_rhythm",
        description="从目标私聊（或群权限开启时放行群里权限人）的真实发言学习分时活跃度，不保存消息内容",
        mode=HookMode.OBSERVE,
        error_policy=ErrorPolicy.SKIP,
    )
    async def record_user_activity(self, message: Optional[Dict[str, Any]] = None,
                                   **kwargs: Any) -> None:
        """观察真实入站私聊；群消息默认忽略，仅在群子开关放行且发言人是权限人时计入。"""
        try:
            if self.world is None:
                return
            cfg = self.config.voice
            if not bool(getattr(cfg, "adaptive_rhythm", True)):
                return
            msg = message if isinstance(message, dict) else kwargs.get("message")
            if not isinstance(msg, dict) or msg.get("is_notify"):
                return
            info = msg.get("message_info") if isinstance(msg.get("message_info"), dict) else {}
            group_stream = self._group_inbound_scope(msg, info, "group_activity_enabled")
            if group_stream == "":
                return
            if group_stream is None:
                if info.get("group_info"):
                    return
                chat_type = str(msg.get("chat_type") or info.get("chat_type") or "").strip().lower()
                if chat_type and chat_type != "private":
                    return
                stream_id = str(msg.get("session_id") or msg.get("stream_id") or "").strip()
                if not stream_id:
                    return
                user_info = info.get("user_info") if isinstance(info.get("user_info"), dict) else {}
                sender = str(user_info.get("user_id") or "").strip()
                if not sender:
                    return
                raw_target = str(getattr(cfg, "target_qq", "") or "").strip()
                if raw_target:
                    qqs = voice_targets.parse_qqs(raw_target)
                    if not qqs or sender not in qqs:
                        return
                # 发送者匹配还不够：只认宿主解析出的目标私聊流，漏带群标记的消息也不混入。
                allowed = await self._hint_streams()
                if stream_id not in allowed:
                    return
            else:
                stream_id = group_stream
                if stream_id not in await self._hint_streams():
                    return
            now = datetime.now().replace(microsecond=0)
            voice_activity.record_user_message(self.world.state, now)
            # 消息频繁时也最多每 5 分钟存一次；正常节拍存档与卸载存档都会带上计数。
            if self._data_dir is not None and now.timestamp() - self._activity_saved_at >= 300:
                self._save()
                self._activity_saved_at = now.timestamp()
        except Exception:  # noqa: BLE001 - 学习失败不能挡住正常聊天与唤醒
            log.debug("分时活跃度观察失败", exc_info=True)

    @HookHandler(
        "chat.receive.after_process",
        name="mai_student_meal_recommendation",
        description="问过对方外食推荐后收下答复（默认同一私聊；可开关允许放行群里权限人回答）",
        mode=HookMode.OBSERVE,
        error_policy=ErrorPolicy.SKIP,
    )
    async def record_meal_recommendation(self, message: Optional[Dict[str, Any]] = None,
                                         **kwargs: Any) -> None:
        try:
            if self.world is None:
                return
            state = self.world.state
            row = meal_dialogue_mod.pending(state)
            if row is None or row.get("status") != "asked":
                return
            msg = message if isinstance(message, dict) else kwargs.get("message")
            if not isinstance(msg, dict) or msg.get("is_notify"):
                return
            info = msg.get("message_info") if isinstance(msg.get("message_info"), dict) else {}
            group_stream = self._group_inbound_scope(msg, info, "group_meal_reply_enabled")
            if group_stream == "":
                return
            if group_stream is not None:
                # 群分支只放行权限人代答私聊里的问菜；row["stream"] 不动，后续「已经点了××」提示仍回私聊提问处。
                stream_id = group_stream
                if stream_id not in await self._hint_streams():
                    return
            else:
                if info.get("group_info"):
                    return
                chat_type = str(msg.get("chat_type") or info.get("chat_type") or "").strip().lower()
                if chat_type and chat_type != "private":
                    return
                stream_id = str(msg.get("session_id") or msg.get("stream_id") or "").strip()
                if not stream_id or stream_id != str(row.get("stream") or ""):
                    return   # 只认刚才问了的那一个私聊，群里起哄或别人来答都不算
                user_info = info.get("user_info") if isinstance(info.get("user_info"), dict) else {}
                sender = str(user_info.get("user_id") or "").strip()
                raw_target = str(getattr(self.config.voice, "target_qq", "") or "").strip()
                if raw_target:
                    qqs = voice_targets.parse_qqs(raw_target)
                    if not sender or not qqs or sender not in qqs:
                        return
                if stream_id not in await self._hint_streams():
                    return
            text = meal_dialogue_mod.message_text(msg)
            if not text:
                return
            now = datetime.now().replace(microsecond=0)
            llm_cfg = getattr(self.config, "llm", None)
            llm_on = bool(getattr(llm_cfg, "enabled", False))
            gen = None
            if llm_on:
                default_task = str(llm_cfg.task_for("polish")) if hasattr(llm_cfg, "task_for") else ""

                async def _gen(prompt: str, _tn: str = default_task) -> str:
                    return await self._llm_generate(prompt, _tn or "utils")

                gen = _gen
            parsed = await meal_dialogue_mod.parse_recommendation_smart(
                text, generate=gen, enabled=llm_on)
            result = meal_dialogue_mod.record_dish_or_delegate(state, parsed, now.timestamp())
            if result != "none":
                self._save()
                log.info("外食推荐已收到（%s）：这一顿按答复来", result)
        except Exception:  # noqa: BLE001 - 闲聊接收失败不能挡住正常对话
            log.debug("外食推荐答复处理失败", exc_info=True)

    # ------------------------------------------------------------ 零花钱：要钱与收钱

    async def _maybe_ask_money(self, now: datetime) -> None:
        """余额低于阈值、不在商量某顿饭时，按原有主动发言门槛找用户要零花钱（说什么交给 planner/LLM）。"""
        if self.world is None or not getattr(getattr(self.config, "world", None), "enabled", True):
            return
        cfg = self.config.voice
        if not bool(getattr(cfg, "money_ask_enabled", True)):
            return
        state = self.world.state
        if meal_dialogue_mod.pending(state) is not None:
            return
        try:
            threshold = float(getattr(cfg, "money_ask_threshold", 120.0) or 120.0)
            cooldown_h = float(getattr(cfg, "money_ask_cooldown_hours", 20.0) or 20.0)
            if not money_flow_mod.should_ask(state, now, threshold=threshold, cooldown_hours=cooldown_h):
                return
        except (TypeError, ValueError):
            return

        try:
            slot_kind = str(((self.world.engine.snapshot(now) or {}).get("now") or {}).get("kind") or "")
        except Exception:  # noqa: BLE001
            slot_kind = ""
        try:
            from .voice import share as share_mod
            blocked = share_mod.gate(state, cfg, now, slot_kind=slot_kind,
                                     quiet_in_class=bool(getattr(cfg, "quiet_in_class", True)))
        except Exception:  # noqa: BLE001
            return
        if blocked or not self._attempt_ready(now, cfg):
            return
        targets = await self._private_speech_targets()
        if not targets:
            return

        fact, why = money_flow_mod.ask_fact_and_why(state)
        impulse = share_mod.Impulse(kind="event", fact=fact, why=why)
        if bool(getattr(cfg, "planner_trigger", True)):
            try:
                if await self._trigger_planner_speech(targets, impulse, now):
                    money_flow_mod.mark_asked(state, now)
                    self._save()
                    return
            except Exception:  # noqa: BLE001 - planner 通道失败退回本地模型润色直发
                log.debug("要钱趋势递给 planner 失败", exc_info=True)

        try:
            text = await self._compose_money_ask_text(state, fact)
            if not text:
                return
            sent = 0
            for stream_id in targets:
                try:
                    await self.ctx.send.text(text, stream_id)
                    sent += 1
                except Exception:  # noqa: BLE001
                    log.debug("要钱消息发送失败（%s）", stream_id, exc_info=True)
            if sent:
                self._note_said(text, impulse, now)
                money_flow_mod.mark_asked(state, now)
                self._save()
        except Exception:  # noqa: BLE001 - 模型没生成好就等下一轮，不硬发固定话术
            log.debug("要钱消息生成失败", exc_info=True)

    async def _compose_money_ask_text(self, state: Any, fact: str) -> str:
        if not bool(getattr(getattr(self.config, "llm", None), "enabled", False)):
            return ""
        prompt = "\n".join([
            "你在给一个你在乎、平时会聊日常的人发微信。你零花钱快花完了，想主动跟他要点钱应急。",
            "要求：用你自己平时的口语，像真人随口撒娇或吐槽一句穷，别端着、别写小作文、别列清单；",
            "只说一句话（10~50字），不要解释你是在扮演，不要出现括号或舞台动作，不要每次都用同一个开头。",
            "想法背景：%s" % fact,
            "只输出你要发出去的那句话本身。",
        ])
        try:
            task = str(self.config.llm.task_for("polish"))
            raw = await self._llm_generate(prompt, task)
        except Exception:  # noqa: BLE001
            return ""
        text = str(raw or "").strip().strip('"“”')
        if not (6 <= len(text) <= 60) or "\n" in text or "{" in text or "}" in text:
            return ""
        return text

    @HookHandler(
        "chat.receive.after_process",
        name="mai_student_money_gift",
        description="对方明确转账/发红包给她时记进余额（私聊默认收；放行群里权限人由子开关控制）",
        mode=HookMode.OBSERVE,
        error_policy=ErrorPolicy.SKIP,
    )
    async def record_money_gift(self, message: Optional[Dict[str, Any]] = None,
                                **kwargs: Any) -> None:
        try:
            if self.world is None or not getattr(getattr(self.config, "world", None), "enabled", True):
                return
            if not bool(getattr(self.config.voice, "money_gift_enabled", True)):
                return
            msg = message if isinstance(message, dict) else kwargs.get("message")
            if not isinstance(msg, dict) or msg.get("is_notify"):
                return
            info = msg.get("message_info") if isinstance(msg.get("message_info"), dict) else {}
            group_stream = self._group_inbound_scope(msg, info, "group_money_gift_enabled")
            if group_stream == "":
                return
            if group_stream is not None:
                stream_id = group_stream
                if stream_id not in await self._hint_streams():
                    return
            else:
                if info.get("group_info"):
                    return
                chat_type = str(msg.get("chat_type") or info.get("chat_type") or "").strip().lower()
                if chat_type and chat_type != "private":
                    return
                stream_id = str(msg.get("session_id") or msg.get("stream_id") or "").strip()
                if not stream_id:
                    return
                user_info = info.get("user_info") if isinstance(info.get("user_info"), dict) else {}
                sender = str(user_info.get("user_id") or "").strip()
                raw_target = str(getattr(self.config.voice, "target_qq", "") or "").strip()
                if raw_target:
                    qqs = voice_targets.parse_qqs(raw_target)
                    if not sender or not qqs or sender not in qqs:
                        return
                if stream_id not in await self._hint_streams():
                    return
            text = meal_dialogue_mod.message_text(msg)
            if not text:
                return
            now = datetime.now().replace(microsecond=0)
            ts = now.timestamp()
            state = self.world.state
            amount = money_flow_mod.parse_gift_amount(
                text, after_ask=money_flow_mod.in_reply_window(state, ts))
            if amount is None:
                return
            msg_id = str(msg.get("message_id") or msg.get("id") or "")
            if money_flow_mod.is_duplicate(state, text, ts, msg_id):
                return
            res = money_flow_mod.apply_gift(state, amount, now, text, msg_id, stream_id=stream_id)
            try:
                append_event_log(self._data_dir, [res["row"]], at=now)
            except Exception:  # noqa: BLE001
                log.debug("收钱事件日志写入失败", exc_info=True)
            self._save()
            log.info("收到用户转账 %g 元，当前余额 %g（已挂起到账提示，交当轮回复自然回应）", res["amount"], res["money"])
        except Exception:  # noqa: BLE001 - 收钱失败不挡正常聊天
            log.debug("转账入账处理失败", exc_info=True)

    @HookHandler(
        "chat.receive.after_process",
        name="mai_student_stuff_gift_promise",
        description="对方答应给她买的小东西/衣服记成你送的并等到货（私聊默认生效；群权限人由子开关控制）",
        mode=HookMode.OBSERVE,
        error_policy=ErrorPolicy.SKIP,
    )
    async def record_stuff_gift_promise(self, message: Optional[Dict[str, Any]] = None,
                                        **kwargs: Any) -> None:
        """识别「给你买XX/送你XX」承诺：不在这里插话，只挂承诺账本等她回家拆开。

        与红包/转账入账完全分开，不受 money_gift_enabled 开关影响；私聊只认原口径，
        群聊需群开关、黑白名单与群送礼子开关放行且发言人为权限人（target_qq ∪ admin_qq）。
        """
        try:
            if self.world is None or not bool(getattr(self.config.world, "enabled", True)):
                return
            cfg_s = getattr(self.config, "stuff", None)
            if cfg_s is None or not getattr(cfg_s, "enabled", True):
                return
            if not bool(getattr(cfg_s, "gift_bind_enabled", True)):
                return
            msg = message if isinstance(message, dict) else kwargs.get("message")
            if not isinstance(msg, dict) or msg.get("is_notify"):
                return
            info = msg.get("message_info") if isinstance(msg.get("message_info"), dict) else {}
            group_stream = self._group_inbound_scope(msg, info, "group_stuff_gift_enabled")
            if group_stream == "":
                return
            if group_stream is not None:
                stream_id = group_stream
                if stream_id not in await self._hint_streams():
                    return
            else:
                if info.get("group_info"):
                    return
                chat_type = str(msg.get("chat_type") or info.get("chat_type") or "").strip().lower()
                if chat_type and chat_type != "private":
                    return
                stream_id = str(msg.get("session_id") or msg.get("stream_id") or "").strip()
                if not stream_id:
                    return
                allowed = await self._hint_streams()
                if stream_id not in allowed:
                    return
                raw_target = str(getattr(self.config.voice, "target_qq", "") or "").strip()
                sender_id = ""
                user_info = info.get("user_info") if isinstance(info.get("user_info"), dict) else {}
                sender_id = str(user_info.get("user_id") or msg.get("user_id") or "").strip()
                if raw_target:
                    qqs = voice_targets.parse_qqs(raw_target)
                    if not sender_id or not qqs or sender_id not in qqs:
                        return

            text = meal_dialogue_mod.message_text(msg)
            now = datetime.now().replace(microsecond=0)
            cfg_w = getattr(self.config, "wardrobe", None)
            allow_clothes = bool(cfg_w is not None and getattr(cfg_w, "enabled", True)
                                 and getattr(cfg_w, "gift_bind_enabled", True))
            matched = stuff_mod.match_gift_promise(text, self.world.state, allow_clothes=allow_clothes)
            if not matched:
                return
            msg_id = str(msg.get("message_id") or msg.get("id") or "")[:64]
            if stuff_mod.add_promise(self.world.state, matched, text, now, msg_id):
                self._save()
                log.info("记下了你答应给她买的东西：%s（等她回收纳地拆开）", matched.get("name"))
        except Exception:  # noqa: BLE001 - 承诺识别失败不影响正常收消息
            log.debug("礼物承诺识别处理失败", exc_info=True)

    @HookHandler(
        "chat.receive.after_process",
        name="mai_student_wake_private",
        description="她睡着时，配置的 QQ 私聊消息把她短暂吵醒",
        mode=HookMode.OBSERVE,
        error_policy=ErrorPolicy.SKIP,
    )
    async def on_private_wake(self, message: Optional[Dict[str, Any]] = None,
                              **kwargs: Any) -> None:
        """只对配置的 target_qq 私聊生效：睡着时唤醒并续期；窗口外/群聊不处理。"""
        try:
            if self.world is None:
                return
            if not bool(getattr(self.config.wake, "enabled", True)):
                return
            msg = message if isinstance(message, dict) else kwargs.get("message")
            if not isinstance(msg, dict) or msg.get("is_notify"):
                return
            info = msg.get("message_info") if isinstance(msg.get("message_info"), dict) else {}
            if info.get("group_info"):
                return
            chat_type = str(msg.get("chat_type") or info.get("chat_type") or "").strip().lower()
            if chat_type == "group":
                return
            stream_id = str(msg.get("session_id") or msg.get("stream_id") or "").strip()
            if not stream_id:
                return
            raw_target = str(getattr(self.config.voice, "target_qq", "") or "").strip()
            if not raw_target:
                return  # 配置为空保持现有行为
            allowed = await self._hint_streams()
            if stream_id not in allowed:
                return
            now = datetime.now().replace(microsecond=0)
            if not self.world.is_sleeping(now) and not self.world.wake_active(now):
                return
            stage = "unknown"
            if self.bridge is not None and getattr(self.bridge, "available", False):
                try:
                    stage = wake_mod.normalize_stage(await self.bridge.sensation())
                except Exception:  # noqa: BLE001 - 身体读不到就按 unknown 降级
                    stage = "unknown"
            hold = float(getattr(self.config.wake, "hold_minutes", 10) or 10)
            result = self.world.wake_for_message(now, stream_id=stream_id, stage=stage,
                                                 hold_minutes=hold)
            if self.bridge is not None and getattr(self.bridge, "available", False):
                try:
                    await self.bridge.wake_by_message(hold_minutes=hold)
                except Exception:  # noqa: BLE001 - 身体叫醒失败不影响学生侧状态
                    log.debug("身体 wake_by_message 调用失败，继续按学生侧唤醒", exc_info=True)
                emotion = result.get("emotion")
                if isinstance(emotion, dict):
                    try:
                        await self.bridge.write([emotion])
                    except Exception:  # noqa: BLE001
                        log.debug("被吵醒情绪写回身体失败", exc_info=True)
            if result.get("status") == "woke":
                log.info("被私聊消息吵醒（睡眠分期=%s，保持 %s 分钟）",
                         result.get("stage"), result.get("hold_minutes"))
        except Exception:  # noqa: BLE001 - 钩子异常不能打断回复主链
            log.debug("私聊唤醒处理失败，按原状态继续", exc_info=True)

    async def _private_speech_targets(self) -> List[str]:
        """纯私聊主动目标流别名（委托 _speech_targets，保持原有测试桩与外部替换行为兼容）。"""
        return list(await self._speech_targets())

    async def _speech_targets(self) -> List[str]:
        """纯私聊主动目标流（与 HEAD 原版 _speech_targets 完全一致）：解析 target_qq 为私聊 stream_id。

        群的目标流不进这里：现状注入名单在 _hint_streams() 里单独追加放行群，
        群主动投递目标由 _group_delivery_targets() 单独解析，保证私聊目标不受群开关影响。
        """
        cfg = self.config.voice
        raw = str(getattr(cfg, "target_qq", "") or "")
        return list(await voice_targets.resolve_targets(
            self.ctx, raw,
            auto_stream=bool(getattr(cfg, "auto_stream", True)),
        ))

    # ------------------------------------------------------------ 群主动发言（独立开关，不挤占私聊）

    async def _group_delivery_targets(self) -> List[str]:
        """群主动发言目标群流：群总开关 + group_proactive_enabled + 过黑白名单的 group_target_ids。"""
        if not self._group_cfg()[0]:
            return []
        voice = getattr(self.config, "voice", None)
        if not bool(getattr(voice, "group_proactive_enabled", False)):
            return []
        raw_groups = str(getattr(voice, "group_target_ids", "") or "").strip()
        if not raw_groups:
            return []
        return voice_targets.resolve_group_targets_from_rows(
            await self._group_rows(), raw_groups, *self._group_cfg())

    def _group_gate_reason(self, now: datetime, *, ignore_hours: bool = False) -> str:
        """群主动独立门槛：不看私聊 daily_limit / said.last_at，只守主动总开关、作息/上课与群自身间隔。"""
        cfg = getattr(self.config, "voice", None)
        if not bool(getattr(cfg, "proactive_enabled", True)):
            return "主动说话总开关关闭"
        slot_kind = ""
        try:
            view = (self.world.snapshot(now) or {}).get("now", {}) if self.world is not None else {}
            slot_kind = str(view.get("kind") or "")
        except Exception:  # noqa: BLE001
            slot_kind = ""
        if not ignore_hours:
            start_hour = int(getattr(cfg, "start_hour", 7) or 0)
            end_hour = int(getattr(cfg, "end_hour", 22) or 22)
            if now.hour < start_hour:
                return "还没到说话的点"
            if now.hour >= end_hour and not (slot_kind in ("free", "break", "meal", "rest") and now.hour <= 23):
                return "已经到睡觉的点了"
        if bool(getattr(cfg, "quiet_in_class", True)) and slot_kind in ("class", "study", "exam"):
            return "在上课，不打扰"
        if slot_kind == "sleep":
            return "睡着了"
        gap = int(getattr(cfg, "min_gap_minutes", 45) or 0)
        last_ts = float(getattr(self, "_group_proactive_last_at", 0.0) or 0.0)
        if gap > 0 and last_ts > 0 and (now.timestamp() - last_ts) < gap * 60:
            return "群主动间隔未到"
        return ""

    async def _trigger_group_planner(self, stream_id: str, impulse: Any) -> bool:
        """把群主动趋势递给目标群的 planner；不登记 _pending_trend、不碰 _last_attempt_at，绝不挤私聊确认槽。"""
        maisaka = getattr(self.ctx, "maisaka", None)
        trigger = getattr(getattr(maisaka, "proactive", None), "trigger", None)
        if not callable(trigger):
            return False
        kind = str(getattr(impulse, "kind", "") or "share")
        reason = trend.trigger_reason(getattr(impulse, "why", ""), getattr(impulse, "fact", ""))
        hint = str(getattr(impulse, "hint", "") or "").strip()
        if hint:
            reason = reason.rstrip("。") + "。" + hint
        if kind in ("photo", "stuff"):
            kind = "share"
        try:
            result = await trigger(stream_id=stream_id, intent=kind, reason=reason)
        except Exception:  # noqa: BLE001
            log.debug("群主动趋势递 planner 失败，退回润色直发", exc_info=True)
            return False
        if isinstance(result, dict) and (result.get("success") is False or result.get("queued") is False):
            log.warning("群主动趋势没有排上轮次，退回润色直发：%s", result)
            return False
        log.info("群主动趋势已递给 planner（%s）：%s",
                 stream_id, str(getattr(impulse, "fact", "") or "")[:50])
        return True

    def _note_group_talked(self, impulse: Any) -> None:
        """群直发成功后只翻篇小物等实物标记；不写 said 账本，不更新 said.last_at 或 _said_today。"""
        if self.world is not None and str(getattr(impulse, "kind", "") or "") == "stuff":
            stuff_mod.mark_talked(self.world.state, str(getattr(impulse, "ref_id", "") or ""))

    def _group_greet_done(self, state: Any, kind: str, key: str) -> bool:
        evo = getattr(state, "evolution", None)
        store = evo.get("group_greet_done") if isinstance(evo, dict) else None
        return bool(isinstance(store, dict) and store.get("date") == str(key)
                    and kind in (store.get("done") or []))

    def _mark_group_greet_done(self, state: Any, kind: str, key: str) -> None:
        evo = getattr(state, "evolution", None)
        if not isinstance(evo, dict):
            return
        store = evo.get("group_greet_done")
        if not isinstance(store, dict) or store.get("date") != str(key):
            store = {"date": str(key), "done": []}
            evo["group_greet_done"] = store
        done = store.setdefault("done", [])
        if isinstance(done, list) and kind not in done:
            done.append(kind)

    async def _maybe_group_greet(self, now: datetime) -> bool:
        """群主动早晚安：独立于私聊 _maybe_greet，写独立的群早晚安账本，每次只往一个投递群发起。"""
        if self.world is None:
            return False
        voice = self.config.voice
        if not bool(getattr(voice, "greeting_enabled", True)):
            return False
        targets = await self._group_delivery_targets()
        if not targets or self._group_gate_reason(now, ignore_hours=True):
            return False
        state = self.world.state
        try:
            now_view = self.world.snapshot(now).get("now", {}) or {}
        except Exception:  # noqa: BLE001
            now_view = {}
        slot_kind = str(now_view.get("kind") or "")
        if slot_kind == "sleep":
            return False
        try:
            today_bounds = self.world.engine._bounds(now.date()) or {}
            prev_bounds = {}
            if now.hour < 3:
                prev_bounds = self.world.engine._bounds(now.date() - timedelta(days=1)) or {}
            bounds = greeting_mod.night_bounds(today_bounds, prev_bounds, now)
            window = int(getattr(voice, "greeting_window_minutes", 45) or 45)
            kind = greeting_mod.pick_kind(state, now, now_view, bounds, window)
        except Exception:  # noqa: BLE001
            return False
        if not kind:
            return False
        lkey = greeting_mod.ledger_key(kind, now)
        if self._group_greet_done(state, kind, lkey):
            return False

        try:
            from .voice import share as share_mod
        except ImportError:  # pragma: no cover - 单测以插件目录为根
            from voice import share as share_mod
        rotated, cur = self._rotate_targets(targets, getattr(self, "_group_proactive_cursor", 0))
        self._group_proactive_cursor = cur
        stream_id = rotated[0]
        impulse = greeting_mod.build_impulse(kind, now_view)
        self._group_proactive_last_at = now.timestamp()

        if bool(getattr(voice, "planner_trigger", True)):
            if await self._trigger_group_planner(stream_id, impulse):
                self._mark_group_greet_done(state, kind, lkey)
                self._save()
                return True
        try:
            text = await share_mod.decide(
                impulse, state, self._llm_generate,
                enabled=bool(getattr(getattr(self.config, "llm", None), "enabled", True)),
                task_name=str(self.config.llm.task_for("polish")),
            )
        except Exception:  # noqa: BLE001
            text = ""
        if text:
            try:
                await self.ctx.send.text(text, stream_id)
            except Exception:  # noqa: BLE001
                log.warning("群早晚安发送失败（%s）", stream_id, exc_info=True)
                self._save()
                return False
            self._mark_group_greet_done(state, kind, lkey)
        self._save()
        return True

    async def _maybe_group_speak(self, now: datetime, events: List[LifeEvent]) -> None:
        """群主动普通分享：候选不含随拍 photo，每次轮换取一个投递群，不动私聊任何计数与冷却。"""
        if self.world is None:
            return
        voice = self.config.voice
        targets = await self._group_delivery_targets()
        if not targets or self._group_gate_reason(now):
            return
        try:
            from .voice import share as share_mod
        except ImportError:  # pragma: no cover - 单测以插件目录为根
            from voice import share as share_mod
        threshold = float(getattr(voice, "share_threshold", 0.55) or 0.55)
        try:
            impulses = [i for i in share_mod.candidates(self.world.state, events,
                                                       threshold=threshold, now=now)
                        if str(getattr(i, "kind", "") or "") != "photo"]
        except Exception:  # noqa: BLE001
            return
        try:
            at_home_now = self._home_status(now)[0]
        except Exception:  # noqa: BLE001
            at_home_now = False
        if not at_home_now:
            impulses = [i for i in impulses if getattr(i, "kind", "") != "stuff"]
        if not impulses:
            return

        rotated, cur = self._rotate_targets(targets, getattr(self, "_group_proactive_cursor", 0))
        self._group_proactive_cursor = cur
        stream_id = rotated[0]
        impulse = impulses[0]
        self._group_proactive_last_at = now.timestamp()

        if bool(getattr(voice, "planner_trigger", True)):
            if await self._trigger_group_planner(stream_id, impulse):
                self._save()
                return
        if not bool(getattr(getattr(self.config, "llm", None), "enabled", True)):
            return
        try:
            text = await share_mod.decide(
                impulse, self.world.state, self._llm_generate,
                enabled=True,
                task_name=str(self.config.llm.task_for("polish")),
            )
        except Exception:  # noqa: BLE001
            text = ""
        if text:
            try:
                await self.ctx.send.text(text, stream_id)
            except Exception:  # noqa: BLE001
                log.warning("群主动消息发送失败（%s）", stream_id, exc_info=True)
                self._save()
                return
            self._note_group_talked(impulse)
        self._save()

    # ------------------------------------------------------------ 人设与联网背景

    def _student_stage(self) -> str:
        world = getattr(self, "world", None)
        state = getattr(world, "state", None)
        return stages_mod.stage_of_state(state) if state is not None else stages_mod.STAGE_SENIOR

    def _student_role_note(self) -> str:
        world = getattr(self, "world", None)
        state = getattr(world, "state", None)
        if state is None:
            return ""
        stage = stages_mod.stage_of_state(state)
        grade = stages_mod.grade_label(stage, getattr(state.career, "grade", 1))
        major = str(getattr(state.career, "major", "") or "").strip()
        if stage == stages_mod.STAGE_COLLEGE and major:
            return "【当前学生角色】%s，%s专业。这是她已经开始的大学日常，课程与专业只是生活背景；课余怎么安排由她自己和身边的人决定。" % (grade, major)
        if stage == stages_mod.STAGE_JUNIOR:
            return "【当前学生角色】%s，在读初中。校园、走读和家庭安排以当前日程为准，说话有初中生的年纪感，别端成年人说教腔。" % grade
        return "【当前学生角色】%s，在读高中。作息、分班与压力按当前模式走；低压时不用把每次考试写成人生大事。" % grade

    @staticmethod
    def _online_request(prompt: str, stage: str, major: str = "") -> tuple[str, Dict[str, str]]:
        text = str(prompt or "")
        food = ("食堂", "窗口", "饭菜", "餐盘", "重油", "重盐", "酸菜鱼", "水煮肉片", "小吃", "外卖", "食堂阿姨")
        study = ("专业课", "必修课", "选修课", "实验课", "专业作业", "课程设计", "这个专业", "本专业")
        hobby = ("模型", "兴趣", "爱好", "社团", "吉他", "画画", "摄影", "追番", "打篮球", "乐高")
        if stage == stages_mod.STAGE_COLLEGE:
            if any(word in text for word in food):
                dish = next((word for word in ("水煮肉片", "酸菜鱼", "麻辣香锅", "螺蛳粉", "烤肉饭") if word in text), "")
                context = {"stage": stage, "cafeteria": "大学食堂"}
                if dish:
                    context["dish"] = dish
                return "cafeteria", context
            if any(word in text for word in study):
                return "major_study", {"stage": stage, "major": major}
            return "student_daily", {"stage": stage, "topic": "宿舍 上课 社团 课余 校园生活"}
        if any(word in text for word in food):
            return "student_daily", {"stage": stage, "topic": "学校食堂 饭菜 价格 走读 校外小吃", "focus": "学生真实评价 日常经验"}
        if any(word in text for word in hobby):
            return "student_daily", {"stage": stage, "topic": "课余爱好 社团 同学 聊天", "focus": "真实感受 有趣日常"}
        return "student_daily", {"stage": stage}

    async def _background_supplement(self, prompt: str) -> str:
        world = getattr(self, "world", None)
        state = getattr(world, "state", None)
        stage = self._student_stage()
        # 文笔规则与是否读到人设、是否联网无关：静态兜底和纯本地模型也能拿到。
        parts: List[str] = [WRITING_GUIDE]
        profile = getattr(self, "_persona", None) or PersonaProfile()
        if profile.available:
            try:
                note = profile.prompt_supplement(900, student_stage=stage)
                if note:
                    parts.append(note + "\n上面的口吻只用于写出她这个人的味道，不要把提示词原句抄进正文。")
            except Exception as exc:  # noqa: BLE001
                log.debug("人设提示生成失败：%s", exc)
        client = getattr(self, "_online", None)
        if client is not None and state is not None:
            major = str(getattr(state.career, "major", "") or "")
            category, context = self._online_request(prompt, stage, major)
            try:
                fetched = await client.prompt_supplement(category, context, max_chars=650, student_stage=stage)
                if fetched:
                    parts.append(fetched + "\n检索只补充环境和常识，不是她亲历过的事；与当前日程或既有事实冲突时，以当前日程为准。")
            except Exception as exc:  # noqa: BLE001
                log.debug("联网背景补充失败，继续本地叙事：%s", exc)
        return "\n\n".join(parts)
    # ------------------------------------------------------------ LLM 润色

    def _record_llm_usage(self, raw: Any, *, task_name: str, status: str, elapsed_ms: int) -> None:
        """每次真实调用都旁路记账；统计故障绝不打断叙事或改变返回值。"""
        ledger = getattr(self, "_usage", None)
        if ledger is None:
            return
        try:
            task = str(task_name or "").strip().lower()
            feature = "narrative" if task == "planner" else ("polish" if task == "utils" else "other")
            result = ledger.record(raw, feature=feature, status=status, elapsed_ms=elapsed_ms, task_name=task)
            if isinstance(result, dict) and result.get("error"):
                log.debug("LLM 用量账本未写入：%s", result.get("error"))
        except Exception as exc:  # noqa: BLE001
            log.debug("LLM 用量记账失败，不影响调用：%s", exc)

    def _record_external_search_usage(self, raw: Any, *, status: str, elapsed_ms: int,
                                      requested_model: str = "", error: str = "") -> None:
        """可选外部模型适配器的旁路记账；未启用或搜索失败均不影响正文生成。"""
        ledger = getattr(self, "_usage", None)
        if ledger is None:
            return
        try:
            shaped = dict(raw) if isinstance(raw, Mapping) else {"success": status == "ok"}
            if error and not shaped.get("error"):
                shaped["error"] = error
            result = ledger.record(shaped, feature="online", status=status, elapsed_ms=elapsed_ms,
                                   task_name="online", requested_model=requested_model)
            if isinstance(result, dict) and result.get("error"):
                log.debug("联网用量账本未写入：%s", result.get("error"))
        except Exception as exc:  # noqa: BLE001
            log.debug("联网用量记账失败，不影响调用：%s", exc)

    async def _llm_generate(self, prompt: str, task_name: str = "") -> str:
        """给表达层用的模型通道。失败就抛，让调用方回退模板。

        task_name 由调用方按职责给（叙事走 planner、润色走 utils）；
        不给就按 polish 那一档兜底。真正发到宿主的每次调用都记入用量账本，
        超时、取消和失败也留记录；不把宿主的全站统计冒充本插件的用量。
        """
        cfg = self.config.llm
        day = datetime.now().date().isoformat()
        if self._llm_day != day:
            self._llm_day = day
            self._llm_used_today = 0
        limit = int(getattr(cfg, "daily_limit", 40) or 0)
        if limit and self._llm_used_today >= limit:
            raise RuntimeError("今日 LLM 额度已用完")
        timeout = float(getattr(cfg, "timeout_seconds", 20.0) or 20.0)
        if not task_name:
            try:
                task_name = cfg.task_for("polish")
            except Exception:  # noqa: BLE001
                task_name = str(getattr(cfg, "model_task", "utils") or "utils")

        background = await self._background_supplement(prompt)
        if background:
            prompt = prompt + "\n\n【生成参考｜不是事实清单】\n" + background

        async def call() -> Any:
            return await self.ctx.llm.generate(prompt, task_name=task_name)

        started = time.perf_counter()
        raw: Any = None
        status = "ok"
        try:
            try:
                raw = await asyncio.wait_for(call(), timeout=timeout)
            except asyncio.TimeoutError:
                status = "timeout"
                raise
            except asyncio.CancelledError:
                status = "cancelled"
                raise
            self._llm_used_today += 1
            if not isinstance(raw, dict):
                status = "invalid"
                raise RuntimeError("LLM 返回不是字典")
            if raw.get("success") is False:
                status = "error"
                raise RuntimeError(str(raw.get("error") or "LLM 调用失败"))
            for key in ("content", "text", "response", "message", "answer"):
                value = raw.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            data = raw.get("data")
            if isinstance(data, dict):
                for key in ("content", "text", "response"):
                    value = data.get(key)
                    if isinstance(value, str) and value.strip():
                        return value.strip()
            status = "invalid"
            raise RuntimeError("LLM 返回里没有可用文本")
        except Exception:
            if status == "ok":
                status = "error"
            raise
        finally:
            self._record_llm_usage(raw, task_name=task_name, status=status,
                                   elapsed_ms=int((time.perf_counter() - started) * 1000))


def create_plugin() -> MaiBotPlugin:
    """新版加载器优先调用的工厂。"""
    return MaiStudentPlugin()
