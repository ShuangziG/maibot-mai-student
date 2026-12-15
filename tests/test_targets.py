# -*- coding: utf-8 -*-
'''通知目标解析：target_qq 只填 QQ 号，由宿主 API 换成私聊 stream_id。'''
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from voice import targets  # noqa: E402


class FakeChat:
    def __init__(self, *, exact=None, private=None, streams=None):
        self.exact = exact
        self.private = private
        self.streams = streams
        self.exact_calls = []
        self.private_calls = 0
        self.auto_calls = []

    async def get_stream_by_user_id(self, *, user_id):
        self.exact_calls.append(user_id)
        if isinstance(self.exact, Exception):
            raise self.exact
        if callable(self.exact):
            return self.exact(user_id)
        return self.exact if self.exact is not None else {}

    async def get_private_streams(self):
        self.private_calls += 1
        if isinstance(self.private, Exception):
            raise self.private
        return self.private if self.private is not None else {}

    async def get_all_streams(self, platform="all_platforms"):
        self.auto_calls.append(platform)
        return self.streams if self.streams is not None else {"streams": []}


def run(raw, chat, auto_stream=True):
    ctx = SimpleNamespace(chat=chat)
    return asyncio.run(targets.resolve_targets(ctx, raw, auto_stream=auto_stream))


def test_single_qq_resolves_private_stream():
    chat = FakeChat(exact={"success": True, "stream": {"stream_id": "s-10001", "user_id": "10001"}})
    assert run("10001", chat) == ["s-10001"]
    assert chat.exact_calls == ["10001"]


def test_multiple_qqs_accept_chinese_comma_and_dedupe():
    chat = FakeChat(exact=lambda user_id: {"stream": {"stream_id": "s-" + user_id, "user_id": user_id}})
    assert run("10001， 10002,10001", chat) == ["s-10001", "s-10002"]


def test_private_stream_fallback_matches_user_id():
    chat = FakeChat(
        exact=RuntimeError("exact lookup unavailable"),
        private={"success": True, "streams": [
            {"stream_id": "s-other", "user_id": "99999"},
            {"stream_id": "s-10001", "user_id": "10001"},
        ]},
    )
    assert run("10001", chat) == ["s-10001"]
    assert chat.private_calls == 1


def test_non_qq_value_is_not_used_as_stream_id():
    chat = FakeChat(exact={"stream": {"stream_id": "must-not-be-used"}})
    assert run("6c3d059eff6ef9ee5ed32acbd3023d48", chat) == []
    assert chat.exact_calls == []


def test_unresolved_qq_returns_empty_without_auto_fallback():
    chat = FakeChat(exact={}, private={"streams": []}, streams={"streams": [{"stream_id": "only-private", "chat_type": "private"}]})
    assert run("10001", chat) == []
    assert chat.auto_calls == []


def test_empty_config_auto_selects_only_single_private_stream():
    chat = FakeChat(streams={"streams": [
        {"stream_id": "s-10001", "chat_type": "private"},
        {"stream_id": "group-1", "chat_type": "group"},
    ]})
    assert run("", chat) == ["s-10001"]
    assert chat.auto_calls == ["all_platforms"]


def test_empty_config_does_not_guess_between_multiple_private_streams():
    chat = FakeChat(streams={"streams": [
        {"stream_id": "s-1", "chat_type": "private"},
        {"stream_id": "s-2", "chat_type": "private"},
    ]})
    assert run("", chat) == []


def test_auto_stream_disabled_returns_empty():
    chat = FakeChat(streams={"streams": [{"stream_id": "only-private", "chat_type": "private"}]})
    assert run("", chat, auto_stream=False) == []
    assert chat.auto_calls == []
