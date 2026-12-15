# -*- coding: utf-8 -*-
"""对外公开 API：让「麦麦身体」把我们当成第三个日程来源。

身体每 5 分钟调一次 maibot-student-life.get_life_state，拿到的形状与它给麦生活
的 get_life_state 同名字段，省一层翻译。三条底线（照便签）：
1. sleep_phase 给不出就留空，**绝不写 awake**——那等于替身体宣布「她醒着」。
2. ready / enabled 任一为 false，身体当作没有信息，保持上次的值。
3. summary 要带具体食物与运动，身体会解析成食材与运动程式。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict

from maibot_sdk import API


class LifeAPI:
    """插件混入：把日程状态以公开 API 暴露出去。"""

    @API("get_life_state", description="给麦麦身体读的日程状态（只读）", version="1", public=True)
    async def get_life_state(self, **kwargs: Any) -> Dict[str, Any]:
        """返回当前时段、下一个计划与睡眠信号。任何异常都退化成 ready=false。"""
        world = getattr(self, "world", None)
        if world is None or getattr(world, "state", None) is None:
            return {"ready": False, "enabled": False, "reason": "world_not_ready"}
        try:
            from .life_state import build_life_state
        except Exception as exc:  # noqa: BLE001 - 模块缺失不该让宿主看到异常
            return {"ready": False, "enabled": False, "reason": "life_state_missing: %s" % exc}
        try:
            now = datetime.now().replace(microsecond=0)
            wake = None
            try:
                wake_fn = getattr(world, "wake_snapshot", None)
                if callable(wake_fn):
                    wake = wake_fn(now)
            except Exception:  # noqa: BLE001
                wake = None
            data = build_life_state(world.state, now, getattr(self, "config", None), wake=wake)
        except Exception as exc:  # noqa: BLE001
            return {"ready": False, "enabled": False, "reason": "build_failed: %s" % exc}
        if not isinstance(data, dict):
            return {"ready": False, "enabled": False, "reason": "bad_payload"}
        return data

    @API("get_life_status", description="get_life_state 的别名（麦织那侧的叫法）", version="1", public=True)
    async def get_life_status(self, **kwargs: Any) -> Dict[str, Any]:
        """兼容叫法：返回同样的日程快照。"""
        return await self.get_life_state(**kwargs)
