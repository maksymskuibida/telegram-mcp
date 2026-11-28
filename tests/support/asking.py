"""Driving one write through the broker's confirmation dialog, step by step, for the tests.

A write is now one call: the broker shows its dialog inside the call and runs the write after
an Allow. Many tests still want to look at the confirmation before they answer it, so
``ask`` starts the call on a connection of its own and returns once its dialog is open (or once
the call ended without one, refused); ``press`` answers that dialog; and ``result`` returns
what the call then returned. ``call`` in ``support.catalog`` and ``send`` in ``support.writes``
pick up a started call's result this way, so ``ask``, ``press``, ``call`` reads like the
person's own steps.

The started calls live in one registry for the test: the fixtures that stop a broker end any
call a test left (``forget_all``), and ``conftest.py`` empties it before each test."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from dataclasses import dataclass
from typing import Any

from support.dialogs import FakeDialog, FakeOpenDialog
from support.rpc import RawClient
from telegram_mcp.broker import server
from telegram_mcp.paths import FixedPaths

WAIT_SECONDS = 10.0


@dataclass(eq=False)
class Started:
    client: RawClient
    task: asyncio.Task[dict[str, Any]]
    screen: FakeOpenDialog | None


_STARTED: dict[str, Started] = {}


def key_of(tool: str, args: Any) -> str:
    return json.dumps([tool, args], sort_keys=True, default=str)


def fake_dialog(paths: FixedPaths) -> FakeDialog:
    """The stand-in dialog the brokers of this test ask (conftest's ``dialog`` fixture)."""
    dialog = server.default_dialog(paths)
    assert isinstance(dialog, FakeDialog), "brokers in tests must use the FakeDialog"
    return dialog


async def tool_call(client: RawClient, tool: str, args: Any) -> dict[str, Any]:
    """One tool.call that may wait for a dialog: no 5 s limit on the answer."""
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tool.call",
        "params": {"tool": tool, "args": args},
    }
    client.writer.write(json.dumps(request).encode() + b"\n")
    await client.writer.drain()
    line = await asyncio.wait_for(client.reader.readline(), WAIT_SECONDS * 3)
    assert line, "the broker closed the connection"
    reply = json.loads(line)
    assert "result" in reply, reply
    result: dict[str, Any] = reply["result"]
    return result


def _last_prompt(paths: FixedPaths) -> dict[str, Any]:
    entries = [json.loads(line) for line in paths.log.read_text(encoding="utf-8").splitlines()]
    prompts: list[dict[str, Any]] = [entry for entry in entries if entry["event"] == "prompt"]
    assert prompts, "no confirmation was logged"
    return prompts[-1]


async def ask(
    paths: FixedPaths, tool: str, args: Any, *, client_name: str | None = "claude-code"
) -> dict[str, Any]:
    """Start the call and wait for its dialog. ``{"decision": "ask", ...}`` while the dialog
    is open, with the logged question and the dialog; ``{"decision": "refuse", ...}`` when
    the call ended with no dialog; ``{"decision": "allow", ...}`` when it ran with none."""
    dialog = fake_dialog(paths)
    shown = len(dialog.opened)
    dialog.script.appendleft("manual")
    client = await RawClient.connect(paths, client_name=client_name)
    task = asyncio.get_running_loop().create_task(tool_call(client, tool, args))
    deadline = time.monotonic() + WAIT_SECONDS
    while len(dialog.opened) == shown and not task.done():
        assert time.monotonic() < deadline, "neither a dialog nor an answer came"
        await asyncio.sleep(0.002)
    if len(dialog.opened) == shown:
        if dialog.script and dialog.script[0] == "manual":
            dialog.script.popleft()
        result = await task
        await client.close()
        if result.get("ok"):
            return {"decision": "allow", "result": result}
        return {"decision": "refuse", **result["error"]}
    screen = dialog.opened[-1]
    _STARTED[key_of(tool, args)] = Started(client, task, screen)
    prompt = _last_prompt(paths)
    return {
        "decision": "ask",
        "approval_id": prompt["approval_id"],
        "question": prompt["content"],
        "dialog": screen,
    }


def press(asked: dict[str, Any], pick: str = "Allow") -> str:
    """The person's button: exactly "Allow" allows, "Deny all" denies all, anything else
    denies (as any other pick in the question box did)."""
    screen: FakeOpenDialog = asked["dialog"]
    if pick == "Allow":
        screen.respond("allow")
        return "confirmed"
    screen.respond("deny_all" if pick == "Deny all" else "deny")
    return "declined"


async def result(tool: str, args: Any) -> dict[str, Any] | None:
    """What a started call returned, or None when none was started for these arguments."""
    started = _STARTED.pop(key_of(tool, args), None)
    if started is None:
        return None
    try:
        return await started.task
    finally:
        await started.client.close()


def forget_started() -> None:
    _STARTED.clear()


async def forget_all() -> None:
    """End every call a test started and left (its dialog closes: nothing runs)."""
    for started in list(_STARTED.values()):
        started.task.cancel()
        with contextlib.suppress(BaseException):
            await started.task
        await started.client.close()
    _STARTED.clear()
