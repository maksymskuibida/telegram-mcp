"""The MCP server through the SDK's in-process client, against a broker on the fake gateway
(BR5.1 to BR5.3, NFR10.2, C5)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import mcp_types as types
import pytest
from mcp import Client

from support.brokers import running_broker, save_fake_session
from support.dialogs import FakeDialog
from support.samples import ALICE
from telegram_mcp.gateway.fake import FakeGateway
from telegram_mcp.mcp_server import INSTRUCTIONS, build_server, client_limit_ms, to_call_result
from telegram_mcp.paths import FixedPaths

SEND = "tg_messages_send"
CLAUDE = types.Implementation(name="claude-code", version="2.1.317")


@pytest.fixture
def paths(home: Path) -> FixedPaths:
    return FixedPaths.from_home(home)


def never_spawn() -> None:
    pytest.fail("the MCP server must not start a broker here")


def payload(result: types.CallToolResult) -> Any:
    assert len(result.content) == 1
    content = result.content[0]
    assert isinstance(content, types.TextContent)
    return json.loads(content.text)


def client(paths: FixedPaths, info: types.Implementation = CLAUDE) -> Client:
    return Client(build_server(paths, spawn=never_spawn), client_info=info)


async def test_lists_every_tool_with_closed_schemas(paths: FixedPaths) -> None:
    async with client(paths) as session:
        listed = await session.list_tools()
    tools = {tool.name: tool for tool in listed.tools}
    assert {"tg_chats_list", SEND, "tg_files_send", "tg_messages_read"} <= set(tools)
    assert len(tools) == 32
    assert all(tool.input_schema["additionalProperties"] is False for tool in tools.values())
    description = tools[SEND].description or ""
    assert description.startswith("The person confirms every send in a dialog on their Mac")


def test_the_instructions_name_the_dialog_not_a_question_box() -> None:
    assert "dialog on their Mac" in INSTRUCTIONS
    assert "question box" not in INSTRUCTIONS
    assert "Do not ask in the chat first" in INSTRUCTIONS


async def test_a_send_shows_the_dialog_inside_the_one_call(
    paths: FixedPaths, fake_gateway: FakeGateway, dialog: FakeDialog
) -> None:
    save_fake_session()
    args = {"chat": str(ALICE.id), "text": "hello from claude"}
    async with running_broker(paths, fake_gateway), client(paths) as session:
        refused = await session.call_tool(SEND, args)
        assert refused.is_error
        assert payload(refused)["code"] == "declined"
        assert fake_gateway.sent == []
        dialog.then("allow")
        sent = await session.call_tool(SEND, {**args, "ask_again": True})
        assert not sent.is_error
        data = payload(sent)
        assert data["chat_id"] == ALICE.id
        assert isinstance(data["message_id"], int)
    assert [d.title for d in dialog.opened] == ["Send this message to «Alice» (user, id 101)?"] * 2
    assert [s.text for s in fake_gateway.sent] == ["hello from claude"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [("90000", 90_000), (" 600000 ", 600_000), ("0", None), ("-5", None), ("2m", None), ("", None)],
)
def test_the_client_limit_is_read_from_mcp_tool_timeout(value: str, expected: int | None) -> None:
    assert client_limit_ms({"MCP_TOOL_TIMEOUT": value}) == expected
    assert client_limit_ms({}) is None


async def test_the_client_limit_reaches_the_broker(
    paths: FixedPaths, fake_gateway: FakeGateway, dialog: FakeDialog
) -> None:
    # NFR2: under a 30 s client limit every write is refused, naming the limit.
    save_fake_session()
    server = build_server(paths, spawn=never_spawn, environ={"MCP_TOOL_TIMEOUT": "30000"})
    async with running_broker(paths, fake_gateway), Client(server, client_info=CLAUDE) as session:
        refused = await session.call_tool(SEND, {"chat": ALICE.id, "text": "x"})
    assert "30 s" in payload(refused)["message"]
    assert dialog.opened == []


async def test_another_client_cannot_write_but_can_read(
    paths: FixedPaths, fake_gateway: FakeGateway
) -> None:
    save_fake_session()
    other = types.Implementation(name="some-desktop-app", version="1")
    async with client(paths, other) as session:
        refused = await session.call_tool(SEND, {"chat": ALICE.id, "text": "x"})
        assert refused.is_error
        assert payload(refused) == {
            "code": "unsupported_client",
            "message": (
                "This client cannot show confirmation prompts; this action is not supported here."
            ),
        }
        async with running_broker(paths, fake_gateway):
            listed = await session.call_tool("tg_chats_list", {})
            assert not listed.is_error
            assert len(payload(listed)["chats"]) == 5


async def test_no_session_is_a_tool_error(paths: FixedPaths, fake_gateway: FakeGateway) -> None:
    async with running_broker(paths, fake_gateway), client(paths) as session:
        result = await session.call_tool("tg_chats_list", {})
    assert result.is_error
    assert payload(result)["code"] == "no_session"
    assert fake_gateway.calls == []


async def test_invalid_arguments_are_a_tool_error_naming_the_argument(
    paths: FixedPaths, fake_gateway: FakeGateway
) -> None:
    save_fake_session()
    async with running_broker(paths, fake_gateway), client(paths) as session:
        result = await session.call_tool("tg_chats_list", {"limit": 500})
    assert result.is_error
    error = payload(result)
    assert error["code"] == "invalid_arguments"
    assert "limit" in error["message"]


def test_the_error_shape_is_code_and_message_plus_retry_after_when_given() -> None:
    plain = to_call_result({"ok": False, "error": {"code": "telegram_error", "message": "m"}})
    assert plain.is_error
    assert payload(plain) == {"code": "telegram_error", "message": "m"}
    waited = to_call_result(
        {"ok": False, "error": {"code": "flood_wait", "message": "w", "retry_after": 120}}
    )
    assert payload(waited) == {"code": "flood_wait", "message": "w", "retry_after": 120}
    nonsense = to_call_result({"ok": False, "error": "x"})
    assert payload(nonsense)["code"] == "telegram_error"


async def test_one_broker_connection_is_kept_for_the_session(
    paths: FixedPaths, fake_gateway: FakeGateway
) -> None:
    save_fake_session()
    async with running_broker(paths, fake_gateway) as broker, client(paths) as session:
        for _ in range(3):
            assert not (await session.call_tool("tg_chats_list", {})).is_error
        status = await broker._status(None, {})
        assert status["clients"] == 1
