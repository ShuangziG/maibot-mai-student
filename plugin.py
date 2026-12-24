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
import uuid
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
from .sim import meal_dialogue as meal_dialogue_mod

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
        # 生活随拍：绘图插件可用性探测缓存与最小间隔（账本落 state.evolution）
        self._photo_probe_done: bool = False
        self._photo_probe_ok: bool = False
        self._photo_last_at: float = 0.0
        self._photo_recovering: set[str] = set()
        # 人设与联网资料是表达层参考，不是硬规则；只在首次开局用来播种。
        self._persona: PersonaProfile = PersonaProfile()
        self._online: Optional[OnlineSearchClient] = None
        # 模型实际用量旁路账本。只记录调用元数据与宿主回传 usage，不含提示词或密钥。
        self._usage: Optional[UsageLedger] = None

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
            later = list(getattr(result, "events", []) or [])
            events.extend(later)
            if later:
                try:
                    append_event_log(self._data_dir, [e.to_dict() for e in later], at=now)
                except Exception:  # noqa: BLE001
                    log.debug("事件日志写入失败", exc_info=True)
            self._last_saved_slots += int(getattr(result, "slots_done", 0) or 0)

        await self._maybe_speak(now, events)
        await self._maybe_send_photo(now, events)

    # ------------------------------------------------------------ 外食时商量一句

    def _hold_for_meal(self, day: Any, slot: Any) -> Optional[Dict[str, Any]]:
        """引擎到饭点时问一句：这顿本来可能去校外吃吗？只试算，不扣款、不写事件。"""
        if self.world is None or meal_dialogue_mod.pending(self.world.state) is not None:
            return None
        state = self.world.state
        day_s, slot_id = day.isoformat(), str(getattr(slot, "id", "") or "")
        if meal_dialogue_mod.is_handled(state, day_s, slot_id):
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
                    meal_dialogue_mod.finish(state, meal_id, "offer_not_confirmed")
                    self._forget_meal_offer(meal_id)
                    self._save()
                    return False
                return True
            if status == "asked":
                try:
                    due_at = float(row.get("deadline_at") or 0.0)
                except (TypeError, ValueError, OverflowError):
                    due_at = 0.0
                if ts >= due_at:
                    meal_dialogue_mod.finish(state, meal_id, "waited_five_minutes_self_choice")
                    self._save()
                    return False
                if meal_dialogue_mod.due_nudge(row, ts):
                    stream_id = str(row.get("stream") or "")
                    if stream_id:
                        try:
                            await self.ctx.send.text(meal_dialogue_mod.nudge_line(state, row), stream_id)
                            meal_dialogue_mod.mark_nudged(state, meal_id, ts)
                            self._save()
                        except Exception:  # noqa: BLE001 - 催一次失败不挡住到点自选
                            log.debug("外食提醒发送失败", exc_info=True)
                return True
            meal_dialogue_mod.finish(state, meal_id, "unknown_state")
            self._forget_meal_offer(meal_id)
            self._save()
            return False
        except Exception:  # noqa: BLE001 - 状态坏了也必须让这顿能继续
            log.exception("外食等待状态处理失败，放行本轮")
            return False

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
        targets = await self._speech_targets()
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
        if not impulses:
            return

        targets = await self._speech_targets()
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
            return

        sent = 0
        for stream_id in targets:
            try:
                await self.ctx.send.text(text, stream_id)
                sent += 1
            except Exception:  # noqa: BLE001
                log.warning("发送失败（%s），本轮不说", stream_id, exc_info=True)
        if not sent:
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
        self._said_today += 1
        self._save()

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
        try:
            result = await trigger(
                stream_id=targets[0],
                intent=str(getattr(impulse, "kind", "") or "share"),
                reason=trend.trigger_reason(getattr(impulse, "why", ""),
                                            getattr(impulse, "fact", "")),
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

    # ------------------------------------------------------------ 生活随拍（联动绘图插件）

    def _photo_ledger(self) -> Dict[str, Any]:
        """随拍账本：挂在 state.evolution 上，随 _save 落盘（request_id 必须先持久化）。"""
        evolution = getattr(self.world.state, "evolution", None)
        if not isinstance(evolution, dict):
            return {"date": "", "count": 0, "recent": []}
        ledger = evolution.get("photo_ledger")
        if not isinstance(ledger, dict):
            ledger = {"date": "", "count": 0, "recent": []}
            evolution["photo_ledger"] = ledger
        return ledger

    async def _maybe_send_photo(self, now: datetime, events: List[LifeEvent]) -> None:
        """自由时间的随拍：挑事件 → 拼画面 → 交给绘图插件，即发即忘。

        开关默认关；绘图插件不可用、没配投递目标、到量了，都只是这次没拍。
        """
        cfg = self.config.photo
        if not getattr(cfg, "enabled", False) or self.world is None:
            return
        if not self._photo_probe_done:
            self._photo_probe_ok = await drawing_bridge.available(self.ctx)
            self._photo_probe_done = True
            if not self._photo_probe_ok:
                log.info("绘图插件不可用或联动开关未开，生活随拍停用")
        if not self._photo_probe_ok:
            return
        # 恢复不受「今天新拍照已够量 / 这一拍没可拍事件」影响，只要桥在线就按原键续查
        self._schedule_photo_recovers()
        day = now.date().isoformat()
        ledger = self._photo_ledger()
        if str(ledger.get("date") or "") != day:
            ledger["date"] = day
            ledger["count"] = 0
        # 账本 recent 跨天保留：隔夜还没确认回执的单子不能被跨天清空丢掉
        recent = ledger.get("recent")
        if isinstance(recent, list) and len(recent) > 20:
            del recent[:-20]
        picked = drawing_bridge.pick_photo_event(events)
        if picked is None:
            return
        limit = max(0, int(getattr(cfg, "daily_limit", 2) or 0))
        if int(ledger.get("count") or 0) >= limit:
            return
        gap_minutes = max(1, int(getattr(cfg, "min_gap_minutes", 90) or 90))
        if now.timestamp() - self._photo_last_at < gap_minutes * 60:
            return
        targets = await self._speech_targets()
        if not targets:
            return  # 没有能收图的私聊，宁可不发也不乱投
        kind, text = picked
        use_self = bool(getattr(cfg, "use_self_reference", True))
        selfie_chance = min(1.0, max(0.0, int(getattr(cfg, "selfie_chance", 30) or 0) / 100.0))
        prompt, is_selfie = drawing_bridge.build_prompt(
            kind, text, random.random(), selfie_chance)
        if is_selfie and not use_self:
            return  # 这次想自拍但自我形象没开：不硬画，等下一个场景
        request_id = uuid.uuid4().hex
        recent = ledger.setdefault("recent", [])
        if not isinstance(recent, list):
            recent = []
            ledger["recent"] = recent
        row: Dict[str, Any] = {"request_id": request_id, "at": now.isoformat(),
                               "kind": kind, "selfie": bool(is_selfie),
                               "status": "submitting", "counted": False}
        recent.append(row)
        del recent[:-20]
        self._photo_last_at = now.timestamp()
        self._save()
        self._tasks.append(asyncio.create_task(
            self._photo_submit(prompt=prompt, stream_id=targets[0],
                               request_id=request_id, selfie=bool(is_selfie),
                               row=row)))

    async def _photo_submit(self, *, prompt: str, stream_id: str,
                            request_id: str, selfie: bool,
                            row: Dict[str, Any]) -> None:
        """后台提交一次随拍。结果只记日志和账本，绝不换键重提；未知回执留给 recover 原键找回。"""
        result = await drawing_bridge.submit_photo(
            self.ctx, prompt=prompt, stream_id=stream_id, request_id=request_id,
            selfie=selfie, self_tags=[])
        now_ts = time.time()
        if isinstance(row, dict):
            status = str(result.get("status") or "unknown")
            row["status"] = status
            if result.get("task_id"):
                row["task_id"] = result["task_id"]
            if result.get("error"):
                row["error"] = result["error"]
            if status == "submission_unknown":
                row["recover_attempts"] = 0
                row["next_recover_at"] = now_ts + 60.0
                row["recover_until"] = now_ts + 45 * 60.0
                row["recover_exhausted"] = False
        if result.get("ok"):
            if self.world is not None:
                ledger = self._photo_ledger()
                ledger["count"] = int(ledger.get("count") or 0) + 1
            if isinstance(row, dict):
                row["counted"] = True
            log.info("随拍已交给绘图插件（%s），生成后直接投递到私聊", result.get("status"))
        else:
            log.warning("随拍没递出去（%s）：%s", result.get("status"),
                        result.get("error"))
        self._save()

    def _schedule_photo_recovers(self, max_attempts: int = 5) -> int:
        """把到点的 `submission_unknown` 行排进后台原键恢复；同一 request_id 同时只跑一个。"""
        if self.world is None:
            return 0
        if not isinstance(getattr(self, "_photo_recovering", None), set):
            self._photo_recovering = set()
        ledger = self._photo_ledger()
        recent = ledger.get("recent")
        if not isinstance(recent, list):
            return 0
        now_ts = time.time()
        spawned = 0
        changed = False
        for row in list(recent):
            if not isinstance(row, dict) or row.get("status") != "submission_unknown":
                continue
            if row.get("recover_exhausted"):
                continue
            rid = str(row.get("request_id") or "").strip()
            if not rid or rid in self._photo_recovering:
                continue
            attempts = int(row.get("recover_attempts") or 0)
            if attempts >= max_attempts:
                row["recover_exhausted"] = True
                changed = True
                continue
            if "recover_until" not in row:
                row["recover_until"] = now_ts + 45 * 60.0
            if now_ts > float(row.get("recover_until") or 0):
                row["recover_exhausted"] = True
                changed = True
                continue
            if now_ts < float(row.get("next_recover_at") or 0):
                continue
            row["recover_attempts"] = attempts + 1
            row["next_recover_at"] = now_ts + 150.0
            self._photo_recovering.add(rid)
            self._tasks.append(asyncio.create_task(
                self._photo_recover_task(row=row, request_id=rid)))
            spawned += 1
            changed = True
        if changed:
            self._save()
        return spawned

    async def _photo_recover_task(self, *, row: Dict[str, Any],
                                  request_id: str, max_attempts: int = 5) -> Dict[str, Any]:
        """执行一次原键 recover；找到任务只按「尚未计过数」补计一次名额，绝不重提。"""
        res: Dict[str, Any] = {}
        try:
            res = await drawing_bridge.recover_photo(
                self.ctx, request_id=request_id, wait_seconds=30.0)
            if not isinstance(res, dict):
                res = {}
            if res.get("task_id"):
                row["task_id"] = str(res["task_id"])
            if res.get("done"):
                row["status"] = str(res.get("status") or "completed")
                row["recover_done"] = True
                ledger = self._photo_ledger()
                row_day = str(row.get("at") or "")[:10]
                if (not row.get("counted")) and res.get("found") and row_day == str(ledger.get("date") or ""):
                    ledger["count"] = int(ledger.get("count") or 0) + 1
                    row["counted"] = True
            elif int(row.get("recover_attempts") or 0) >= max_attempts or time.time() > float(row.get("recover_until") or 0):
                row["recover_exhausted"] = True
            err_code = str(res.get("error_code") or "")
            err_msg = str(res.get("error") or "")
            if res.get("found"):
                row.pop("recover_error", None)
            else:
                row["recover_error"] = err_code or err_msg
            log.info("随拍原键恢复（%s）：status=%s found=%s done=%s",
                     request_id[:12], row.get("status"), bool(res.get("found")), bool(res.get("done")))
            return res
        finally:
            self._photo_recovering.discard(request_id)
            self._save()

    # ------------------------------------------------------------ 现状注入

    async def _hint_streams(self) -> List[str]:
        """现状只注入「她会说话的那几个流」，与主动投递目标同一份名单。"""
        now_ts = datetime.now().timestamp()
        if self._hint_streams_cache is not None and now_ts - self._hint_streams_cache_at < 300:
            return self._hint_streams_cache
        streams = await self._speech_targets()
        self._hint_streams_cache = streams
        self._hint_streams_cache_at = now_ts
        return streams

    def _trend_snapshot(self) -> tuple:
        """注入要用的三样：此刻时段 / needs / 今天最近一条事件。"""
        if self.world is None:
            return {}, {}, []
        try:
            data = self.world.snapshot(datetime.now())
            view = data.get("now", {}) or {}
            needs = data.get("needs", {}) or {}
            events = (data.get("today", {}) or {}).get("events") or []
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
        if not bool(getattr(self.config.voice, "inject_hints", True)):
            return None
        if self.world is None:
            return None
        stream_id = trend.describe_stream(**kwargs)
        if not stream_id:
            return None
        try:
            allowed = await self._hint_streams()
            if allowed and stream_id not in allowed:
                return None
            if self._hint_throttled("planner:" + stream_id):
                return None
            view, needs, events = self._trend_snapshot()
            planner_text, _ = trend.trend_texts(view, needs, events)
            if not planner_text:
                return None
            planner_text = "\n".join(x for x in (self._student_role_note(), WRITING_GUIDE, planner_text) if x)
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
            if not bool(getattr(self.config.voice, "inject_hints", True)):
                return self._hook_continue(payload)
            if self.world is None:
                return self._hook_continue(payload)
            stream_id = trend.describe_stream(**kwargs)
            if not stream_id:
                return self._hook_continue(payload)
            allowed = await self._hint_streams()
            if allowed and stream_id not in allowed:
                return self._hook_continue(payload)
            if self._hint_throttled("replyer:" + stream_id):
                return self._hook_continue(payload)
            view, needs, events = self._trend_snapshot()
            _, replyer_text = trend.trend_texts(view, needs, events)
            if not replyer_text:
                return self._hook_continue(payload)
            replyer_text = "\n".join(x for x in (self._student_role_note(), WRITING_GUIDE, replyer_text) if x)
            if payload is None:
                payload = dict(kwargs)  # 整体回传
            appended = trend.append_extra_prompt(payload, replyer_text)
            if not appended:
                return self._hook_continue(payload)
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
        description="只从目标对象的真实私聊学习分时活跃度，不保存消息内容",
        mode=HookMode.OBSERVE,
        error_policy=ErrorPolicy.SKIP,
    )
    async def record_user_activity(self, message: Optional[Dict[str, Any]] = None,
                                   **kwargs: Any) -> None:
        """观察真实入站私聊；群聊、通知、非目标对象与其他私聊全部排除。"""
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
        description="问过对方外食推荐后，只从同一私聊收下那道菜或交还选择权的答复",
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
            result = meal_dialogue_mod.record_answer(state, text, now.timestamp())
            if result != "none":
                self._save()
                log.info("外食推荐已收到（%s）：这一顿按答复来", result)
        except Exception:  # noqa: BLE001 - 闲聊接收失败不能挡住正常对话
            log.debug("外食推荐答复处理失败", exc_info=True)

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

    async def _speech_targets(self) -> List[str]:
        """发给谁：配置里写的是 QQ 号，发送前解析成宿主私聊流 stream_id。

        留空时仍只在「只有一条私聊流」时自动用它；解析不到就沉默，
        不把 QQ 号或非 QQ 号内容直接当作 stream_id 发出去。
        """
        cfg = self.config.voice
        raw = str(getattr(cfg, "target_qq", "") or "")
        return await voice_targets.resolve_targets(
            self.ctx, raw,
            auto_stream=bool(getattr(cfg, "auto_stream", True)),
        )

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
