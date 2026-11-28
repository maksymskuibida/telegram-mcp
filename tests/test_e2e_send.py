"""The send flow end to end: the MCP server and the broker each run as their own process, as
Claude Code runs them, on the fake gateway; the broker's dialog is the stand-in helper process
(FR1.2, NFR2; FR4.1 to FR4.4 and FR9.1 of the first release).

A dialog left open needs 120 s to give up, so that path runs with the broker in this process,
the stand-in dialog and an injected clock; everything else is real processes talking over the
real socket."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import mcp_types as types
import pytest
from mcp import Client, StdioServerParameters

from support.brokers import FakeClock, running_broker, save_fake_session, subprocess_brokers
from support.dialogs import FakeDialog
from support.file_keyring import FileKeyring
from support.flows import SEND, answer_dialogs, shown_dialogs
from support.samples import ALICE, TEAM
from telegram_mcp.gateway.fake import FAKE_RECORD_NAME, FakeGateway
from telegram_mcp.mcp_server import build_server
from telegram_mcp.paths import FixedPaths

__all__ = ["subprocess_brokers"]

CLAUDE = types.Implementation(name="claude-code", version="2.1.317")


def sent_texts(home: Path) -> list[str]:
    record = home / FAKE_RECORD_NAME
    if not record.exists():
        return []
    calls = [json.loads(line) for line in record.read_text().splitlines()]
    return [call["args"]["text"] for call in calls if call["call"] == "send_text"]


def payload(result: types.CallToolResult) -> Any:
    content = result.content[0]
    assert isinstance(content, types.TextContent)
    return json.loads(content.text)


@pytest.fixture(autouse=True)
def logged_in_for_subprocesses(home: Path) -> None:
    """The subprocesses read the session from the test's file keyring."""
    keyring = FileKeyring()
    keyring.set_password("telegram-mcp", "session", "1Be2e-session-value-for-tests")
    keyring.set_password("telegram-mcp", "api_id", "4242")
    keyring.set_password("telegram-mcp", "api_hash", "ab" * 16)


@contextlib.asynccontextmanager
async def claude_code_session() -> AsyncIterator[Client]:
    """`telegram-mcp serve` started over stdio, as Claude Code starts it."""
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "telegram_mcp.cli", "serve"], env=os.environ.copy()
    )
    async with Client(server, client_info=CLAUDE) as client:
        yield client


@pytest.mark.usefixtures("subprocess_brokers")
async def test_one_allow_in_the_dialog_sends_once(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = home / "dialogs.jsonl"
    answer_dialogs(monkeypatch, "allow", record)
    args: dict[str, Any] = {"chat": ALICE.id, "text": 'Hello from the end-to-end test\n"quoted"'}
    async with claude_code_session() as session:
        listed = await session.call_tool("tg_chats_list", {})
        assert not listed.is_error
        assert len(payload(listed)["chats"]) == 5
        assert shown_dialogs(record) == []  # a read asks nothing

        sent = await session.call_tool(SEND, args)
        assert not sent.is_error, payload(sent)
        assert payload(sent)["chat_id"] == ALICE.id
    assert sent_texts(home) == [args["text"]]
    assert shown_dialogs(record) == [
        {
            "title": "Send this message to «Alice» (user, id 101)?",
            "lines": ["Hello from the end-to-end test", '"quoted"'],
            "waiting": 0,
        }
    ]
    log = FixedPaths.from_home(home).log.read_text()
    assert '"decision":"allowed"' in log


@pytest.mark.usefixtures("subprocess_brokers")
async def test_a_deny_in_the_dialog_sends_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = home / "dialogs.jsonl"
    answer_dialogs(monkeypatch, "deny", record)
    args: dict[str, Any] = {"chat": TEAM.id, "text": "denied in the dialog"}
    async with claude_code_session() as session:
        first = await session.call_tool(SEND, args)
        again = await session.call_tool(SEND, args)
    assert payload(first)["code"] == "declined"
    assert payload(again)["code"] == "declined"  # remembered for 60 s: no second dialog
    assert len(shown_dialogs(record)) == 1
    assert sent_texts(home) == []


@pytest.mark.usefixtures("subprocess_brokers")
async def test_with_no_desktop_the_write_is_refused_and_nothing_is_sent(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer_dialogs(monkeypatch, "unavailable", home / "dialogs.jsonl")
    async with claude_code_session() as session:
        refused = await session.call_tool(SEND, {"chat": ALICE.id, "text": "over ssh"})
    assert payload(refused)["code"] == "telegram_error"
    assert "no confirmation dialog could be shown" in payload(refused)["message"]
    assert sent_texts(home) == []


async def test_an_unanswered_dialog_times_out_after_120_seconds(
    home: Path, dialog: FakeDialog
) -> None:
    save_fake_session()
    paths = FixedPaths.from_home(home)
    clock = FakeClock()
    gateway = FakeGateway(chats=[ALICE])
    args = {"chat": ALICE.id, "text": "too late"}

    def no_spawn() -> None:
        pytest.fail("the broker runs in this process")

    dialog.then("never")
    async with (
        running_broker(paths, gateway, clock=clock),
        Client(build_server(paths, spawn=no_spawn), client_info=CLAUDE) as client,
    ):
        pending = asyncio.ensure_future(client.call_tool(SEND, args))
        for _ in range(400):
            if dialog.opened:
                break
            await asyncio.sleep(0.005)
        clock.advance(121)
        result = await asyncio.wait_for(pending, 5)
        again = await client.call_tool(SEND, args)
    assert payload(result)["code"] == "timed_out"
    assert payload(again)["code"] == "timed_out"  # remembered for 60 s
    assert len(dialog.opened) == 1
    assert dialog.last.closed
    assert gateway.sent == []
    assert '"decision":"timed_out"' in paths.log.read_text()
