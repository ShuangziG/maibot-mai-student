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


# ---------------------------------------------------------------- 群聊目标与黑白名单


def parse_group_ids(raw: Any) -> List[str]:
    """把逗号/顿号/分号/空白分隔的群号拆成去重列表；非纯数字段不当作群号。"""
    text = str(raw or "").replace("，", ",")
    for sep in ("、", "；", ";", " ", "\t", "\r", "\n"):
        text = text.replace(sep, ",")
    out: List[str] = []
    for part in text.split(","):
        token = part.strip()
        if token.isdigit() and token not in out:
            out.append(token)
    return out


def group_mode_token(value: Any) -> str:
    """名单模式 → 内部 token（whitelist / blacklist）。"""
    return "blacklist" if str(value or "").strip().lower() in ("blacklist", "黑名单") else "whitelist"


def group_allowed(group_id: Any, enabled: Any, mode: Any, raw_list: Any) -> bool:
    """黑白名单判定：总开关关一律 False；白名单只放行名单内（空=不放行）；黑名单放行名单外（空=全放行）。"""
    if not enabled:
        return False
    gid = str(group_id or "").strip()
    if not gid:
        return False
    listed = parse_group_ids(raw_list)
    if group_mode_token(mode) == "blacklist":
        return gid not in listed
    return gid in listed


def group_id_from_message(msg: Any) -> str:
    """从入站消息里取真实 group_id（兼容 message_info.group_info 与顶层字段）。"""
    if not isinstance(msg, dict):
        return ""
    info = msg.get("message_info") if isinstance(msg.get("message_info"), dict) else {}
    group_info = info.get("group_info")
    gid = ""
    if isinstance(group_info, dict):
        gid = str(group_info.get("group_id") or "").strip()
    elif group_info is not None and hasattr(group_info, "group_id"):
        gid = str(getattr(group_info, "group_id", "") or "").strip()
    return gid or str(msg.get("group_id") or info.get("group_id") or "").strip()


async def fetch_group_streams(ctx: Any) -> List[Dict[str, str]]:
    """用清单已声明的 chat.get_all_streams 枚举群会话，返回去重的 [{stream_id, group_id}]。

    行里缺少 group_id 的群流不返回：拿不到真实群号就无法核对黑白名单，宁可不用也不猜。
    """
    chat = getattr(ctx, "chat", None) if ctx is not None else None
    getter = getattr(chat, "get_all_streams", None) if chat is not None else None
    if not callable(getter):
        return []
    try:
        result = await getter(platform="all_platforms")
    except Exception:  # noqa: BLE001
        log.debug("枚举群会话列表失败", exc_info=True)
        return []
    rows = (result.get("streams") if isinstance(result, dict)
            and isinstance(result.get("streams"), list) else result)
    out: List[Dict[str, str]] = []
    seen = set()
    for item in _stream_dicts(rows):
        sid = _stream_id(item)
        ginfo = item.get("group_info") if isinstance(item.get("group_info"), dict) else {}
        gid = _as_text(item.get("group_id") or ginfo.get("group_id"))
        chat_type = str(item.get("chat_type") or "").strip().lower()
        is_group = chat_type == "group" or bool(gid) or bool(item.get("is_group_session"))
        if not is_group or not sid or not gid or sid in seen:
            continue
        seen.add(sid)
        out.append({"stream_id": sid, "group_id": gid})
    return out


def resolve_group_targets_from_rows(rows: Any, raw_target_groups: Any,
                                    enabled: Any, mode: Any, raw_list: Any) -> List[str]:
    """主动投递群号 → stream_id 列表：按配置顺序返回，且每个群都必须过黑白名单。"""
    wanted = parse_group_ids(raw_target_groups)
    if not wanted:
        return []
    by_gid: Dict[str, str] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        gid = str(row.get("group_id") or "").strip()
        sid = str(row.get("stream_id") or "").strip()
        if gid and sid and gid not in by_gid:
            by_gid[gid] = sid
    out: List[str] = []
    for gid in wanted:
        sid = by_gid.get(gid)
        if sid and group_allowed(gid, enabled, mode, raw_list) and sid not in out:
            out.append(sid)
    return out


def allowed_group_streams_from_rows(rows: Any, enabled: Any, mode: Any, raw_list: Any) -> List[str]:
    """所有通过黑白名单的群会话 stream_id（用于现状注入与入站会话范围校验，不代表主动投递目标）。"""
    out: List[str] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        gid = str(row.get("group_id") or "").strip()
        sid = str(row.get("stream_id") or "").strip()
        if sid and group_allowed(gid, enabled, mode, raw_list) and sid not in out:
            out.append(sid)
    return out
