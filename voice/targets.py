# -*- coding: utf-8 -*-
'''主动说话的目标解析：配置里只写 QQ 号，发送前换成宿主私聊流 stream_id。

宿主 send.text 需要的是会话 stream_id，不是 QQ 号。这里参考麦生活插件的做法：
先问 ctx.chat.get_stream_by_user_id(user_id=qq)，拿不到再从
get_private_streams() 里按 user_id 找。解析失败宁可返回空，也不把 QQ 号
直接当作 stream_id 发出去。
'''
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List

log = logging.getLogger(__name__)


def _as_text(value: Any) -> str:
    return str(value or "").strip()


def _stream_dicts(value: Any, depth: int = 0) -> Iterable[Dict[str, Any]]:
    """遍历 SDK 字典、列表和模型对象中的会话记录，并限制递归深度。"""
    if depth > 5:
        return
    if hasattr(value, "model_dump"):
        try:
            value = value.model_dump()
        except Exception:  # noqa: BLE001
            return
    elif not isinstance(value, (dict, list, tuple, str, bytes)) and hasattr(value, "__dict__"):
        try:
            value = dict(vars(value))
        except Exception:  # noqa: BLE001
            return
    if isinstance(value, dict):
        if value.get("stream_id") or value.get("session_id"):
            yield value
        for nested in value.values():
            if isinstance(nested, (dict, list, tuple)) or hasattr(nested, "model_dump"):
                yield from _stream_dicts(nested, depth + 1)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            yield from _stream_dicts(nested, depth + 1)


def _stream_id(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    for item in _stream_dicts(value):
        sid = _as_text(item.get("stream_id") or item.get("session_id"))
        if sid:
            return sid
    return ""


def _user_id(item: Dict[str, Any]) -> str:
    direct = _as_text(item.get("user_id"))
    info = item.get("user_info") if isinstance(item.get("user_info"), dict) else {}
    return direct or _as_text(info.get("user_id"))


def parse_qqs(raw: Any) -> List[str]:
    """把逗号分隔的配置拆成 QQ 号列表；非纯数字内容不当作 QQ 号。"""
    text = str(raw or "").replace("，", ",")
    return [part.strip() for part in text.split(",") if part.strip().isdigit()]


async def _resolve_private_stream(ctx: Any, qq: str) -> str:
    chat = getattr(ctx, "chat", None)
    if chat is None:
        return ""
    exact = getattr(chat, "get_stream_by_user_id", None)
    if callable(exact):
        try:
            info = await exact(user_id=qq)
        except Exception:  # noqa: BLE001 - 宿主查询失败时继续尝试枚举
            log.debug("按 QQ 号查私聊流失败：%s", qq, exc_info=True)
        else:
            sid = _stream_id(info)
            if sid:
                return sid
    lister = getattr(chat, "get_private_streams", None)
    if callable(lister):
        try:
            result = await lister()
        except Exception:  # noqa: BLE001
            log.debug("枚举私聊流失败", exc_info=True)
        else:
            for item in _stream_dicts(result):
                if _user_id(item) == qq:
                    sid = _stream_id(item)
                    if sid:
                        return sid
    return ""


async def _auto_private_stream(ctx: Any) -> List[str]:
    chat = getattr(ctx, "chat", None)
    getter = getattr(chat, "get_all_streams", None)
    if not callable(getter):
        return []
    try:
        result = await getter(platform="all_platforms")
    except Exception:  # noqa: BLE001 - 没这个能力或宿主报错：沉默
        log.debug("拿不到聊天流列表，主动说话先欠着", exc_info=True)
        return []
    rows = result.get("streams") if isinstance(result, dict) else result
    if not isinstance(rows, list):
        return []
    private = [str(row.get("stream_id") or "") for row in rows
               if isinstance(row, dict) and str(row.get("chat_type") or "") == "private"]
    private = [sid for sid in private if sid]
    if len(private) == 1:
        return private
    log.debug("有 %d 条私聊流，不猜，主动说话先欠着", len(private))
    return []


async def resolve_targets(ctx: Any, raw: Any, *, auto_stream: bool = True) -> List[str]:
    """把 target_qq 里的 QQ 号解析成私聊 stream_id 列表。"""
    text = str(raw or "").strip()
    if text:
        targets: List[str] = []
        for qq in parse_qqs(text):
            sid = await _resolve_private_stream(ctx, qq)
            if not sid:
                log.debug("投递目标 QQ %s 没有解析到私聊流，本轮跳过", qq)
                continue
            if sid not in targets:
                targets.append(sid)
        return targets
    if not bool(auto_stream):
        return []
    return await _auto_private_stream(ctx)
