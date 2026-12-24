# -*- coding: utf-8 -*-
"""拍照发图桥：把「她此刻的一角」交给绘图插件画出来，直接投递到目标私聊。

定位（和 trend / body_bridge 同款）：
- 学生侧只负责「挑事件、拼 prompt、递 request」；画不画得出来、发没发到，
  都是绘图插件（maimai-drawpic-plugin）联动 API 的事；
- 提交即发即忘：带 stream_id 时由绘图插件在生成后自己投递，本侧不等待、
  不轮询、不自动重画；request_id 由调用方在提交前持久化，回执丢失以后
  可以按原键恢复，这里绝不换键重提；
- 自拍类随拍走绘图插件的自我参考图库（self_reference=required + tags）；
  图库没配或全局开关没开会收到 SELF_REFERENCE_* 错误，照常静默记录。
- 全程不抛异常：绘图插件不在、联动关闭、审核拒绝，都只是这次没拍成。
"""
from __future__ import annotations

import asyncio
import random
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:  # 宿主按包加载：<plugin>.interfaces.drawing_bridge
    from ..vendor.maimai_drawing_client import DrawingClient, DrawingError
    from ..core import calendar as calendar_mod
except ImportError:  # pragma: no cover - 冒烟/单测以插件目录为根
    from vendor.maimai_drawing_client import DrawingClient, DrawingError
    from core import calendar as calendar_mod

DRAWING_PLUGIN_ID = "maimai-drawpic-plugin"

#: 每类活动可拍的画面。都是「眼前一角」的具体物，不写抽象词。
_SCENES: Dict[str, Tuple[str, ...]] = {
    "outdoors": (
        "楼下小卖部门口的天空",
        "小区里走到一半的路灯和树影",
        "傍晚回家路上的巷子口",
        "阳台上能看见的那一小块天",
    ),
    "meal": (
        "刚端上桌的那份饭",
        "校门口小店买的晚餐",
        "吃到一半的晚饭盘子",
    ),
    "hobby": (
        "书桌上摊开的手工一角",
        "游戏打到一半的屏幕",
        "写作业写到一半的桌面",
    ),
    "free": (
        "眼前随手一拍的桌面一角",
        "窗外刚好好看的一小片云",
    ),
    # 假期/春节画面：年夜饭、春联、雪景等具体物，不写抽象词
    "holiday": (
        "刚贴好的红春联和门框上的福字",
        "桌上摆得满满当当的年夜饭，清蒸鱼和饺子冒着热气",
        "窗外飘雪，楼下屋檐下挂着的红灯笼",
        "年货袋里露出来的砂糖橘、瓜子和糖果",
        "茶几上摆好的果盘、瓜子和春晚亮着的电视屏幕一角",
        "手里刚拆开的压岁红包",
    ),
}

#: 自拍画面（走自我参考图库时用）。
_SELFIE_SCENES: Tuple[str, ...] = (
    "对着镜子随手来了一张",
    "写字写累了自拍了一张",
    "出门前随手拍了一张",
)


# ---------------------------------------------------------------- 探测

async def available(ctx: Any) -> bool:
    """绘图插件装没装、联动开关开没开。只读探测，结果由调用方缓存。"""
    try:
        async with asyncio.timeout(6.0):
            response = await ctx.api.call(DRAWING_PLUGIN_ID + ".drawpic_models")
    except Exception:  # noqa: BLE001 - 不在线/没装/联动关闭都算不可用
        return False
    return isinstance(response, dict) and bool(response.get("models"))


# ---------------------------------------------------------------- 挑事件、拼 prompt

_TAG_TO_KIND: Dict[str, str] = {
    "outdoors": "outdoors",
    "meal": "meal",
    "hobby": "hobby",
    "rest": "free",
    "scroll": "free",
    "social": "free",
    "chores": "free",
    "study": "free",
}


def pick_photo_event(events: Sequence[Any]) -> Optional[Tuple[str, str]]:
    """从本轮事件里挑一条可拍的：自由生活、吃饭和明确标了 `photo_scene` 的假期画面。

    返回 (kind, 事件原文)；没有可拍的就 None。课堂、考试不拍——那些轮不到
    她掏手机。
    """
    for event in events:
        if not getattr(event, "text", ""):
            continue
        meta = getattr(event, "meta", None)
        if not isinstance(meta, dict):
            continue
        text = str(getattr(event, "text", "")).strip()
        if not text:
            continue
        explicit = str(meta.get("photo_scene") or "")
        if explicit in _SCENES:
            return explicit, text
        if not meta.get("free_time"):
            continue
        # 活动标签在 meta["intent_tag"]（decision.to_meta()），生活事件另存 meta["trend"]
        tag = str(meta.get("intent_tag") or meta.get("trend") or "")
        kind = _TAG_TO_KIND.get(tag)
        if kind is None:
            continue
        # 假期里的普通出门/宅家随拍，三分之一概率用节日画面池（按文本确定性判定，不靠进程 hash）
        if kind in ("outdoors", "free"):
            try:
                from datetime import date as _date
                ev_day = _date.fromisoformat(str(getattr(event, "at", "") or "")[:10])
                on_holiday = bool(calendar_mod.holiday_name(ev_day))
            except ValueError:
                on_holiday = False
            if on_holiday and sum(ord(ch) for ch in text) % 3 == 0:
                return "holiday", text
        return kind, text
    return None


def build_prompt(kind: str, text: str, roll: float, selfie_chance: float) -> Tuple[str, bool]:
    """把事件翻成一条绘图 prompt。返回 (prompt, 是否自拍)。

    text 是事实锚（她刚干了什么），画面从词池里挑一个具体的；roll 是调用方
    掷好的骰子（0~1），低于 selfie_chance 就拍自拍。不出现文字水印。
    """
    scene = random.choice(_SCENES.get(kind, _SCENES["free"]))
    if roll < selfie_chance:
        selfie = random.choice(_SELFIE_SCENES)
        prompt = (
            "手机前置随手拍的生活照片：年轻女生%s，画面里有%s的痕迹，"
            "自然光线，真实生活感，不出现任何文字或水印" % (selfie, text[:24])
        )
        return prompt, True
    prompt = (
        "手机随手拍的生活照片：%s，和她刚%s有关的一角，"
        "自然光线，真实生活感，不出现任何文字或水印" % (scene, text[:24])
    )
    return prompt, False


# ---------------------------------------------------------------- 提交

def _reference_options(selfie: bool, self_tags: List[str]) -> Dict[str, Any]:
    """自拍走自我参考；没配 tags 时交给绘图插件用默认形象图。"""
    if not selfie:
        return {}
    options: Dict[str, Any] = {"self_reference": "required"}
    if self_tags:
        options["self_reference_tags"] = list(self_tags)
    return options


async def submit_photo(ctx: Any, *, prompt: str, stream_id: str, request_id: str,
                       selfie: bool, self_tags: List[str]) -> Dict[str, Any]:
    """提交一次随拍。返回 {"ok", "status", "task_id", "request_id", "error"}。

    不等待生成：带 stream_id 的任务由绘图插件负责投递；回执不可信时保留
    request_id，绝不换键重提。
    """
    try:
        client = DrawingClient(ctx.api, rpc_timeout=8.0)
        options = _reference_options(selfie, self_tags)
        kwargs: Dict[str, Any] = {"stream_id": stream_id}
        if options:
            kwargs["reference_options"] = options
        handle = await client.submit(prompt, request_id=request_id, **kwargs)
    except DrawingError as exc:
        return {"ok": False, "status": str(getattr(exc, "code", "") or ""),
                "task_id": "", "request_id": request_id, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - 传输层失败也不能打断主循环
        return {"ok": False, "status": "submission_unknown",
                "task_id": "", "request_id": request_id, "error": str(exc)}
    return {"ok": bool(getattr(handle, "task_id", None)),
            "status": str(getattr(handle, "status", "") or ""),
            "task_id": str(getattr(handle, "task_id", "") or ""),
            "request_id": request_id,
            "error": str(getattr(handle, "error", "") or "")}


# ---------------------------------------------------------------- 原键恢复（绝不重提）

async def recover_photo(ctx: Any, *, request_id: str, wait_seconds: float = 30.0) -> Dict[str, Any]:
    """按原 `request_id` 找回任务并等它到终态，绝不重新提交 prompt、不换键。

    返回字段：
    - `found`：服务端确实找到了这条任务（拿到 task_id）；
    - `done`：已到终态（completed / failed / rejected / unconfirmed 等），不用再查；
    - `retryable`：还可以稍后再用同一个 request_id 调 `recover_photo`；
    - `status` / `task_id` / `error_code` / `error`：原样信息，供账本记录。
    """
    req_id = str(request_id or "").strip()
    if not req_id:
        return {"found": False, "done": True, "retryable": False, "status": "invalid_request_id",
                "task_id": "", "request_id": "", "error_code": "", "error": "request_id 为空"}
    try:
        client = DrawingClient(ctx.api, rpc_timeout=8.0)
        result = await client.recover(req_id, wait_seconds=float(wait_seconds), read_images=False)
    except Exception as exc:  # noqa: BLE001 - 恢复失败不能打断主循环
        return {"found": False, "done": False, "retryable": True, "status": "submission_unknown",
                "task_id": "", "request_id": req_id, "error_code": "RPC_ERROR", "error": str(exc)}

    task_id = str(getattr(result, "task_id", "") or "")
    status = str(getattr(result, "status", "") or ("submission_unknown" if not task_id else "unknown"))
    err = getattr(result, "error", None)
    err_code = str(getattr(err, "code", "") or "") if err is not None else ""
    err_msg = str(err or "") if err is not None else ""
    # 有 task_id 且不在 pending/running：服务端任务已落定（成或败都不再重查）
    done = bool(task_id) and status not in ("pending", "running")
    return {
        "found": bool(task_id),
        "done": done,
        "retryable": not done,
        "status": status,
        "task_id": task_id,
        "request_id": req_id,
        "error_code": err_code,
        "error": err_msg,
    }
