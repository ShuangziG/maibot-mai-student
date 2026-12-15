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
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from maibot_sdk import HookHandler, MaiBotPlugin
from maibot_sdk.types import ErrorPolicy, HookMode, HookOrder

from .config import MaiStudentConfig
from .core import wake as wake_mod
from .core.models import LifeEvent, WorldState
from .core.store import append_event_log, clear_state, load_state, save_state
from .core.world import SimWorld
from .interfaces import trend
from .interfaces.body_bridge import BodyBridge, NullBridge
from .interfaces.life_api import LifeAPI
from .interfaces.webui import WebUI
from .voice import targets as voice_targets

log = logging.getLogger(__name__)

BODY_PLUGIN_ID = "maibot-body-emulator"


class _TrendEcho:
    """回复出来后补记账用的轻冲动替身（只带 fact/why 两个字段）。"""

    def __init__(self, fact: str, why: str) -> None:
        self.fact = fact
        self.why = why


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
        # 现状注入的节流与流白名单缓存
        self._hint_last: Dict[str, float] = {}
        # 注意：这里不能叫 _hint_streams，否则会遮蔽同名方法 _hint_streams()
        self._hint_streams_cache: Optional[List[str]] = None
        self._hint_streams_cache_at: float = 0.0

    # ------------------------------------------------------------ 生命周期

    async def on_load(self) -> None:
        """加载：定数据目录 → 读档 → 建世界 → 探身体 → 起节拍。"""
        self._resolve_data_dir()
        self._ensure_world()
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
        self._save()
        log.info("麦麦生活-可能是学生 已卸载")

    async def on_config_update(self, scope: str, config_data: Dict[str, Any], version: str) -> None:
        """配置热更新：难度/种子变了就重建世界；其余只影响下一次推进。"""
        old = getattr(self.world.state.meta, "difficulty", None) if self.world else None
        new = getattr(self.config.world, "difficulty", None)
        if old and new and old != new:
            log.warning("难度从 %s 改为 %s：保留进度，但校历与作息按新难度重算", old, new)
            if self.world is not None:
                self.world.state.meta.difficulty = str(new)
                self._save()
        log.info("配置已更新（scope=%s version=%s）", scope, version)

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

        state = self._new_state()
        if int(seed or 0) > 0:
            state.meta.seed = int(seed)
        self.world = SimWorld(state, bridge=self.bridge, cfg=self.config)
        self.world.on_link_change = self._write_link_status
        self.world.ensure_roster()
        self.last_tick_result = None
        self._save()
        self._write_link_status()
        log.info("世界已重建：旧种子 %s → 新种子 %s（旧档在 archive/）",
                 old_seed, state.meta.seed)
        return {"ok": True, "old_seed": old_seed, "seed": int(state.meta.seed),
                "difficulty": state.meta.difficulty,
                "npcs": len(getattr(state, "npcs", []) or []),
                "classmates": len(getattr(state, "klass", []) or [])}

    def _new_state(self) -> WorldState:
        cfg = self.config.world
        now = datetime.now().replace(microsecond=0)
        seed = int(getattr(cfg, "seed", 0) or 0)
        if seed <= 0:
            seed = int(now.timestamp()) % 2_000_000_000
        st = WorldState()
        st.meta.seed = seed
        st.meta.difficulty = str(getattr(cfg, "difficulty", "normal") or "normal")
        st.meta.created_at = now.isoformat()
        st.meta.last_tick = now.isoformat()
        st.self_state.nickname = str(getattr(cfg, "student_name", "麦麦") or "麦麦")
        st.career.grade = int(getattr(cfg, "grade", 1) or 1)
        st.career.term = int(getattr(cfg, "term", 1) or 1)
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
        result = self.world.tick(now, origin="tick")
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

        await self._maybe_speak(now, events)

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

        # 新路：递趋势给宿主 planner。她想说什么只作为现状提示，说不说、
        # 怎么说由 planner 判断。宿主没接这个通道时退回自己润色直发。
        if bool(getattr(cfg, "planner_trigger", True)):
            if await self._trigger_planner_speech(targets, impulse):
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

    def _note_said(self, text: str, impulse: Any, now: datetime) -> None:
        """记一次开口。text 可为空（planner 触发先占额度，回复出来再补文本）。"""
        try:
            from .core import intent as intent_mod
        except ImportError:  # pragma: no cover - 单测以插件目录为根
            from core import intent as intent_mod
        intent_mod.record_said(self.world.state, text,
                               str(getattr(impulse, "why", "") or ""),
                               now.replace(microsecond=0).isoformat(), now.date())
        self._said_today += 1
        self._save()

    async def _trigger_planner_speech(self, targets: List[str], impulse: Any) -> bool:
        """把「她想说」递给宿主 planner（ctx.maisaka.proactive.trigger）。

        只递趋势不递结论：reason 是她的现状，不带任何「去聊×」的指令。
        计数照记（额度与冷却生效）；文本账先空着，等回复真的出去由
        replyer.after_response 钩子补上——触发不等于说出去了。
        """
        if not targets or self.world is None:
            return False
        maisaka = getattr(self.ctx, "maisaka", None)
        trigger = getattr(getattr(maisaka, "proactive", None), "trigger", None)
        if not callable(trigger):
            return False
        try:
            await trigger(
                stream_id=targets[0],
                intent=str(getattr(impulse, "kind", "") or "share"),
                reason=trend.trigger_reason(getattr(impulse, "why", ""),
                                            getattr(impulse, "fact", "")),
            )
        except Exception:  # noqa: BLE001 - 通道不在就退回老路径
            log.debug("proactive.trigger 没递出去，退回自己润色直发", exc_info=True)
            return False
        now = datetime.now()
        self._pending_trend = {
            "stream": targets[0],
            "fact": str(getattr(impulse, "fact", "") or ""),
            "why": str(getattr(impulse, "why", "") or ""),
            "at": now.timestamp(),
        }
        self._note_said("", impulse, now)
        log.info("趋势已递给 planner（%s）",
                 str(getattr(impulse, "fact", "") or getattr(impulse, "why", ""))[:50])
        return True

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
            items, ok = trend.append_to_system(kwargs.get("items"), planner_text)
            if not ok:
                return None
            payload = dict(kwargs)  # 整体回传，绝不只回传白名单键
            payload["items"] = items
            return {"action": "continue", "modified_kwargs": payload}
        except Exception:  # noqa: BLE001 - 钩子异常不能打断主链
            log.debug("现状注入 planner 失败，本轮跳过", exc_info=True)
            return None

    @HookHandler(
        trend.HOOK_REPLYER,
        name="mai_student_trend_replyer",
        description="把一句她现状的趋势摘要追加进回复要求",
        mode=HookMode.BLOCKING,
        order=HookOrder.LATE,
        error_policy=ErrorPolicy.SKIP,
    )
    async def inject_replyer_trend(self, **kwargs: Any) -> Optional[Dict[str, Any]]:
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
            if self._hint_throttled("replyer:" + stream_id):
                return None
            view, needs, events = self._trend_snapshot()
            _, replyer_text = trend.trend_texts(view, needs, events)
            if not replyer_text:
                return None
            payload = dict(kwargs)  # 整体回传
            appended = trend.append_extra_prompt(payload, replyer_text)
            if not appended:
                return None
            return {"action": "continue", "modified_kwargs": payload}
        except Exception:  # noqa: BLE001
            log.debug("现状注入 replyer 失败，本轮跳过", exc_info=True)
            return None

    @HookHandler(
        trend.HOOK_REPLYER_DONE,
        name="mai_student_trend_record",
        description="回复发出后核对：递出去的趋势真的被说出来了没有",
        mode=HookMode.OBSERVE,
        error_policy=ErrorPolicy.SKIP,
    )
    async def record_after_reply(self, **kwargs: Any) -> None:
        pending = self._pending_trend
        if not isinstance(pending, dict):
            return
        try:
            if datetime.now().timestamp() - float(pending.get("at") or 0.0) > 600:
                self._pending_trend = None
                return
            response = str(kwargs.get("response") or "")
            if not response:
                return
            fact = str(pending.get("fact") or "")
            head = fact[:12]
            if head and head in response:
                now = datetime.now()
                self._note_said(response, _TrendEcho(fact, pending.get("why") or ""), now)
            self._pending_trend = None
        except Exception:  # noqa: BLE001
            log.debug("趋势记账失败", exc_info=True)
            self._pending_trend = None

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

    # ------------------------------------------------------------ LLM 润色

    async def _llm_generate(self, prompt: str, task_name: str = "") -> str:
        """给表达层用的模型通道。失败就抛，让调用方回退模板。

        task_name 由调用方按职责给（叙事走 planner、润色走 utils）；
        不给就按 polish 那一档兜底。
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

        async def call() -> Any:
            return await self.ctx.llm.generate(prompt, task_name=task_name)

        raw = await asyncio.wait_for(call(), timeout=timeout)
        self._llm_used_today += 1
        if not isinstance(raw, dict):
            raise RuntimeError("LLM 返回不是字典")
        if raw.get("success") is False:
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
        raise RuntimeError("LLM 返回里没有可用文本")


def create_plugin() -> MaiBotPlugin:
    """新版加载器优先调用的工厂。"""
    return MaiStudentPlugin()
