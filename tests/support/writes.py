"""Confirming and sending messages through an in-process broker, for the scheduling tests.

A send is one call: ``confirm`` starts it on a connection of its own, presses Allow in its
dialog and returns the approval id; ``send`` then returns what that call returned (or makes a
new call when none was started for the text)."""

from __future__ import annotations

import asyncio
from typing import Any

from support import asking
from support.rpc import RawClient
from support.samples import ALICE
from telegram_mcp.paths import FixedPaths

SEND = "tg_messages_send"
LIST = "tg_chats_list"


def send_args(text: str) -> dict[str, Any]:
    return {"chat": ALICE.id, "text": text}


async def confirm(paths: FixedPaths, text: str) -> str:
    """Start a send of ``text`` and allow it in its dialog; returns the approval id."""
    asked = await asking.ask(paths, SEND, send_args(text))
    assert asked["decision"] == "ask", asked
    asking.press(asked)
    return str(asked["approval_id"])


async def send(client: RawClient, text: str, seconds: float = 5.0) -> dict[str, Any]:
    started = asking.result(SEND, send_args(text))
    result: dict[str, Any] | None = await asyncio.wait_for(started, seconds)
    if result is not None:
        return result
    called: dict[str, Any] = await asyncio.wait_for(
        client.result("tool.call", {"tool": SEND, "args": send_args(text)}), seconds
    )
    return called


async def list_chats(client: RawClient, seconds: float = 5.0) -> dict[str, Any]:
    result: dict[str, Any] = await asyncio.wait_for(
        client.result("tool.call", {"tool": LIST, "args": {}}), seconds
    )
    return result
