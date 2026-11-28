"""The broker's write path with its own confirmation dialog, written before the broker change
(team Testing Posture: confirmation logic is test-first).

Covers FR1.2 (the dialog is shown inside the write call, whatever reaches it), FR1.4 (only Allow
runs a write), FR1.5 (one Allow, one call; remembered outcomes), FR1.6.2 to FR1.6.4 (Deny all,
at most 10 open, dropping what the caller can no longer receive), FR1.7 (no dialog, no write),
FR1.9 (every outcome logged, redacted), FR2.1 and FR2.3 (no socket method confirms; the old hook
is refused), NFR1 and NFR2; and the older rules that still hold: BR3.9, BR5.3, NFR2.2, NFR2.3,
NFR2.5 and NFR11.6. Over a real Unix socket with the fake gateway and the stand-in dialog."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from support.dialogs import FakeDialog
from support.memory_keyring import MemoryKeyring
from support.rpc import RawClient
from support.samples import ALICE, fake_secrets
from telegram_mcp.broker import jsonrpc
from telegram_mcp.broker.server import Broker
from telegram_mcp.consent import (
    DECLINED_ALL_MESSAGE,
    DECLINED_MESSAGE,
    TIMED_OUT_MESSAGE,
    TOO_MANY_MESSAGE,
)
from telegram_mcp.gateway.fake import FakeGateway
from telegram_mcp.gateway.models import (
    ChatNotFound,
    ChatRef,
    FloodWait,
    GatewayTimeout,
    NotAuthorized,
    OutcomeUnknown,
    TelegramError,
)
from telegram_mcp.paths import FixedPaths
from telegram_mcp.vault import SessionVault, StoredSession

SEND = "tg_messages_send"
SEND_ARGS = {"chat": ALICE.id, "text": "hello from the test"}
SEND_TITLE = "Send this message to «Alice» (user, id 101)?"


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 11, 12, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def paths(home: Path) -> FixedPaths:
    return FixedPaths.from_home(home)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def logged_in() -> StoredSession:
    values = fake_secrets()
    stored = StoredSession(values.session, values.api_id, values.api_hash)
    SessionVault().save(stored)
    return stored


@pytest.fixture
async def start_broker(
    paths: FixedPaths, fake_gateway: FakeGateway, clock: FakeClock
) -> AsyncIterator[Callable[..., Any]]:
    started: list[Broker] = []

    async def start(**options: Any) -> Broker:
        broker = Broker(
            paths,
            gateway_factory=lambda session, api_id, api_hash: fake_gateway,
            clock=clock,
            **options,
        )
        await broker.start()
        started.append(broker)
        return broker

    yield start
    for broker in started:
        await broker.stop()


async def call(client: RawClient, args: dict[str, Any] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = await client.result(
        "tool.call", {"tool": SEND, "args": args if args is not None else SEND_ARGS}
    )
    return result


async def hello(paths: FixedPaths, **params: Any) -> RawClient:
    raw = await RawClient.open(paths)
    reply = await raw.call(
        "hello",
        {
            "protocol": 1,
            "secret": paths.secret.read_text().strip(),
            "client": "mcp-server",
            "package_version": "test",
            "client_name": "claude-code",
            "client_version": "1.0",
            **params,
        },
    )
    assert "result" in reply, reply
    return raw


def start_call(
    client: RawClient, args: dict[str, Any] | None = None
) -> asyncio.Task[dict[str, Any]]:
    """A write call that waits for its dialog; the test answers it."""

    async def run() -> dict[str, Any]:
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tool.call",
            "params": {"tool": SEND, "args": args if args is not None else SEND_ARGS},
        }
        client.writer.write(json.dumps(request).encode() + b"\n")
        await client.writer.drain()
        line = await asyncio.wait_for(client.reader.readline(), 30)
        assert line, "the broker closed the connection"
        result: dict[str, Any] = json.loads(line)["result"]
        return result

    return asyncio.get_running_loop().create_task(run())


async def until(condition: Callable[[], bool], seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the condition did not hold in time"
        await asyncio.sleep(0.005)


def entries(paths: FixedPaths) -> list[dict[str, Any]]:
    return [json.loads(line) for line in paths.log.read_text(encoding="utf-8").splitlines()]


def decisions(paths: FixedPaths) -> list[str]:
    return [e["decision"] for e in entries(paths) if e["event"] == "decision"]


# FR1.2, FR1.4, NFR1: the dialog, inside the call ---------------------------------------------


@pytest.mark.usefixtures("logged_in")
async def test_one_allow_runs_exactly_one_send(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
) -> None:
    await start_broker()
    dialog.then("allow")
    server = await RawClient.connect(paths)
    first = await call(server)
    assert first["ok"] is True, first
    assert first["data"]["chat_id"] == ALICE.id
    assert dialog.last.content.title == SEND_TITLE
    assert dialog.last.content.lines == (SEND_ARGS["text"],)
    assert dialog.last.closed
    second = await call(server)  # one Allow covers one call: a new dialog, denied
    assert second["error"]["code"] == "declined"
    assert len(dialog.opened) == 2
    assert [sent.text for sent in fake_gateway.sent] == [SEND_ARGS["text"]]


@pytest.mark.usefixtures("logged_in")
async def test_a_direct_write_from_a_client_holding_the_secret_shows_the_dialog(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
) -> None:
    # NFR1: no earlier check step; the write call itself asks, and a Deny sends nothing.
    await start_broker()
    raw = await hello(paths)
    refused = await call(raw)
    assert refused == {"ok": False, "error": {"code": "declined", "message": DECLINED_MESSAGE}}
    assert [d.title for d in dialog.opened] == [SEND_TITLE]
    assert fake_gateway.sent == []


@pytest.mark.usefixtures("logged_in")
async def test_a_send_to_your_own_chat_names_your_saved_messages(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
) -> None:
    own_id = fake_gateway.account.id
    fake_gateway.chats.append(ChatRef(id=own_id, name=fake_gateway.account.name, type="user"))
    await start_broker()
    await call(await RawClient.connect(paths), {"chat": own_id, "text": "note to self"})
    assert dialog.last.title == f"Send this message to your Saved Messages (id {own_id})?"


@pytest.mark.usefixtures("logged_in")
async def test_a_deny_sends_nothing_and_is_remembered_for_60_s(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
    clock: FakeClock,
) -> None:
    # The window maps Return, Escape and the close button to Deny (test_confirm_window).
    await start_broker()
    server = await RawClient.connect(paths)
    assert (await call(server))["error"] == {"code": "declined", "message": DECLINED_MESSAGE}
    clock.advance(60)
    assert (await call(server))["error"]["code"] == "declined"
    assert len(dialog.opened) == 1  # remembered: no new dialog
    clock.advance(1)
    dialog.then("allow")
    assert (await call(server))["ok"] is True
    assert len(fake_gateway.sent) == 1


@pytest.mark.usefixtures("logged_in")
async def test_ask_again_shows_a_new_dialog_after_a_deny(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
) -> None:
    await start_broker()
    server = await RawClient.connect(paths)
    await call(server)
    dialog.then("allow")
    done = await call(server, {**SEND_ARGS, "ask_again": True})
    assert done["ok"] is True
    assert len(dialog.opened) == 2
    assert len(fake_gateway.sent) == 1


@pytest.mark.usefixtures("logged_in")
async def test_an_unanswered_dialog_times_out_at_120_s_and_sends_nothing(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
    clock: FakeClock,
) -> None:
    await start_broker()
    dialog.then("never")
    pending = start_call(await RawClient.connect(paths))
    await until(lambda: len(dialog.opened) == 1)
    clock.advance(118)
    await asyncio.sleep(0.1)
    assert not pending.done()
    clock.advance(4)
    result = await pending
    assert result["error"] == {"code": "timed_out", "message": TIMED_OUT_MESSAGE}
    assert dialog.last.closed
    assert fake_gateway.sent == []
    again = await call(await RawClient.connect(paths))
    assert again["error"]["code"] == "timed_out"  # remembered: no new dialog
    assert len(dialog.opened) == 1


@pytest.mark.usefixtures("logged_in")
async def test_a_send_goes_to_the_chat_the_dialog_named(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
) -> None:
    # BR3.9: what runs is what was shown, even if Telegram changed while the dialog was open.
    await start_broker()
    dialog.then("manual")
    pending = start_call(await RawClient.connect(paths))
    await until(lambda: len(dialog.opened) == 1)
    fake_gateway.chats.clear()
    calls_before = len(fake_gateway.calls)
    dialog.last.respond("allow")
    assert (await pending)["ok"] is True
    assert fake_gateway.sent[0].message.chat_id == ALICE.id
    assert "resolve_chat" not in [name for name, _ in fake_gateway.calls[calls_before:]]


# FR2.1, FR2.3: nothing a client sends confirms --------------------------------------------------


@pytest.mark.parametrize("method", ["approval.answer", "approval.check"])
@pytest.mark.usefixtures("logged_in")
async def test_the_old_approval_methods_are_unknown(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
    method: str,
) -> None:
    await start_broker()
    dialog.then("manual")
    pending = start_call(await RawClient.connect(paths))
    await until(lambda: len(dialog.opened) == 1)
    attacker = await RawClient.connect(paths)
    reply = await attacker.call(
        method,
        {"question": "[tg-aaaaaaaaaa] x", "options": ["Allow", "Deny"], "pick": "Allow"},
    )
    assert reply["error"]["code"] == jsonrpc.METHOD_NOT_FOUND
    assert not pending.done()  # the write still waits for the person
    dialog.last.respond("deny")
    assert (await pending)["error"]["code"] == "declined"
    assert fake_gateway.sent == []


@pytest.mark.usefixtures("logged_in")
async def test_an_old_approval_hook_is_refused_at_hello_with_the_reinstall_message(
    start_broker: Callable[..., Any], paths: FixedPaths, dialog: FakeDialog
) -> None:
    broker = await start_broker()
    raw = await RawClient.open(paths)
    reply = await raw.call(
        "hello",
        {
            "protocol": 1,
            "secret": paths.secret.read_text().strip(),
            "client": "approval-hook",
            "package_version": "0.1.0",
        },
    )
    assert reply["error"]["code"] == jsonrpc.INVALID_REQUEST
    assert reply["error"]["message"] == (
        "this telegram-mcp plugin and its background process do not match; reinstall the plugin"
    )
    assert await asyncio.wait_for(raw.reader.read(), 5) == b""  # the connection is closed
    assert broker.gate.open_count() == 0


# FR1.6.2, FR1.6.3, FR1.6.4: the queue through the broker ----------------------------------------


@pytest.mark.usefixtures("logged_in")
async def test_ten_open_then_the_eleventh_is_refused_and_deny_all_answers_them_all(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
) -> None:
    broker = await start_broker()
    dialog.then("manual")
    pending: list[asyncio.Task[dict[str, Any]]] = []
    for number in range(10):
        pending.append(
            start_call(await RawClient.connect(paths), {**SEND_ARGS, "text": f"n{number}"})
        )
        await until(lambda: broker.confirmations.open_count == len(pending))
    assert len(dialog.opened) == 1
    assert dialog.last.waiting == 9
    refused = await call(await RawClient.connect(paths), {**SEND_ARGS, "text": "eleventh"})
    assert refused["error"] == {"code": "telegram_error", "message": TOO_MANY_MESSAGE}
    assert len(dialog.opened) == 1
    dialog.last.respond("deny_all")
    results = await asyncio.gather(*pending)
    assert [r["error"] for r in results] == [
        {"code": "declined", "message": DECLINED_ALL_MESSAGE}
    ] * 10
    assert decisions(paths).count("declined_all") == 10
    assert fake_gateway.sent == []
    # Each counts as a Deny: a repeat gets the same reason with no dialog.
    again = await call(await RawClient.connect(paths), {**SEND_ARGS, "text": "n3"})
    assert again["error"]["message"] == DECLINED_ALL_MESSAGE
    assert len(dialog.opened) == 1
    # The cap refusal was not remembered: the eleventh now shows a dialog.
    retried = await call(await RawClient.connect(paths), {**SEND_ARGS, "text": "eleventh"})
    assert retried["error"]["code"] == "declined"
    assert len(dialog.opened) == 2


@pytest.mark.usefixtures("logged_in")
async def test_a_write_whose_caller_left_while_its_dialog_was_open_is_never_sent(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
) -> None:
    broker = await start_broker()
    dialog.then("manual")
    caller = await RawClient.connect(paths)
    start_call(caller)
    await until(lambda: len(dialog.opened) == 1)
    screen = dialog.last
    await caller.close()
    await until(lambda: screen.closed)
    screen.respond("allow")  # too late: the dialog is gone
    await until(lambda: broker.gate.open_count() == 0)
    await asyncio.sleep(0.1)
    assert fake_gateway.sent == []
    assert decisions(paths) == ["dropped"]
    # Not remembered: the same call shows a dialog again.
    dialog.then("allow")
    assert (await call(await RawClient.connect(paths)))["ok"] is True
    assert len(fake_gateway.sent) == 1


@pytest.mark.usefixtures("logged_in")
async def test_a_waiting_write_near_its_callers_limit_is_dropped_without_a_dialog(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
    clock: FakeClock,
) -> None:
    broker = await start_broker()
    dialog.then("manual")
    first = start_call(await RawClient.connect(paths))
    await until(lambda: len(dialog.opened) == 1)
    late = start_call(await hello(paths, client_limit_ms=60_000), {**SEND_ARGS, "text": "late"})
    await until(lambda: broker.confirmations.open_count == 2)
    clock.advance(50)
    result = await late
    assert result["error"] == {"code": "timed_out", "message": TIMED_OUT_MESSAGE}
    assert len(dialog.opened) == 1
    dialog.last.respond("deny")
    await first
    assert fake_gateway.sent == []


# NFR2: the client's tool-call limit -----------------------------------------------------------


@pytest.mark.usefixtures("logged_in")
async def test_a_client_limit_under_40_s_refuses_every_write_without_a_dialog(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
) -> None:
    await start_broker()
    refused = await call(await hello(paths, client_limit_ms=30_000))
    assert refused["error"]["code"] == "telegram_error"
    assert "30 s" in refused["error"]["message"]
    assert "MCP_TOOL_TIMEOUT" in refused["error"]["message"]
    assert dialog.opened == []
    assert fake_gateway.sent == []


@pytest.mark.usefixtures("logged_in")
async def test_under_a_60_s_client_limit_the_dialog_gives_up_at_50_s(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    dialog: FakeDialog,
    clock: FakeClock,
) -> None:
    await start_broker()
    dialog.then("never")
    pending = start_call(await hello(paths, client_limit_ms=60_000))
    await until(lambda: len(dialog.opened) == 1)
    clock.advance(48)
    await asyncio.sleep(0.1)
    assert not pending.done()
    clock.advance(4)
    assert (await pending)["error"]["code"] == "timed_out"


@pytest.mark.parametrize("value", [0, -5, True, "60000", 1.5])
@pytest.mark.usefixtures("logged_in")
async def test_a_bad_client_limit_is_ignored(
    start_broker: Callable[..., Any], paths: FixedPaths, dialog: FakeDialog, value: object
) -> None:
    await start_broker()
    refused = await call(await hello(paths, client_limit_ms=value))
    assert refused["error"]["code"] == "declined"  # the dialog was shown, with the default limit
    assert len(dialog.opened) == 1


# FR1.7: no desktop, no write --------------------------------------------------------------------


@pytest.mark.usefixtures("logged_in")
async def test_a_dialog_that_cannot_be_shown_refuses_the_write_and_says_why(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
) -> None:
    broker = await start_broker()
    dialog.then("unavailable")
    server = await RawClient.connect(paths)
    refused = await call(server)
    assert refused["error"]["code"] == "telegram_error"
    assert "no confirmation dialog could be shown" in refused["error"]["message"]
    assert fake_gateway.sent == []
    assert broker.gate.open_count() == 0
    assert decisions(paths) == ["unavailable"]
    dialog.then("allow")  # not remembered: the next call asks
    assert (await call(server))["ok"] is True


# FR1.9: every outcome is logged, redacted --------------------------------------------------------


async def test_the_prompt_and_the_decision_are_logged_redacted(
    start_broker: Callable[..., Any], paths: FixedPaths, dialog: FakeDialog
) -> None:
    # BR8.2, NFR1.5: a broker that started with no session reads the vault again, and gives the
    # redactor the new secrets, before it writes the first entry holding the caller's text.
    await start_broker()
    values = fake_secrets()
    SessionVault().save(StoredSession(values.session, values.api_id, values.api_hash))
    text = f"my hash is {values.api_hash} and my session {values.session}"
    dialog.then("allow")
    assert (await call(await RawClient.connect(paths), {"chat": ALICE.id, "text": text}))["ok"]
    log = paths.log.read_text(encoding="utf-8")
    assert values.api_hash not in log
    assert values.session not in log
    logged = entries(paths)
    assert [e["event"] for e in logged] == ["call", "prompt", "decision", "result"]
    assert all("[redacted]" in e["content"] for e in logged[:2])
    assert logged[2]["decision"] == "allowed"
    assert logged[1]["approval_id"] == logged[2]["approval_id"] == logged[3]["approval_id"]


@pytest.mark.usefixtures("logged_in")
async def test_a_confirmation_that_cannot_be_logged_is_never_shown(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker = await start_broker()
    append = broker.log.append

    def refuse_prompts(entry: Any) -> None:
        if entry.event == "prompt":
            raise OSError("disk full")
        append(entry)

    monkeypatch.setattr(broker.log, "append", refuse_prompts)
    refused = await call(await RawClient.connect(paths))
    assert refused["error"]["code"] == "telegram_error"
    assert "activity log" in refused["error"]["message"]
    assert dialog.opened == []
    assert broker.gate.open_count() == 0


@pytest.mark.usefixtures("logged_in")
async def test_a_write_whose_call_cannot_be_logged_is_refused_before_any_dialog(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
) -> None:
    await start_broker()
    paths.log.unlink(missing_ok=True)
    paths.log.mkdir()
    server = await RawClient.connect(paths)
    refused = await call(server)
    assert refused["error"]["code"] == "telegram_error"
    assert "activity log" in refused["error"]["message"]
    assert dialog.opened == []
    paths.log.rmdir()
    dialog.then("allow")
    assert (await call(server))["ok"] is True
    assert len(fake_gateway.sent) == 1


# Refusals before the dialog (NFR2.2) ----------------------------------------------------------


@pytest.mark.parametrize(
    ("setup", "code"),
    [("nothing stored", "no_session"), ("locked", "keychain_locked")],
)
async def test_a_vault_failure_stops_before_any_telegram_call_or_dialog(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    memory_keyring: MemoryKeyring,
    dialog: FakeDialog,
    setup: str,
    code: str,
) -> None:
    broker = await start_broker()
    memory_keyring.locked = setup == "locked"
    server = await RawClient.connect(paths)
    assert (await call(server))["error"]["code"] == code
    listed = await server.result("tool.call", {"tool": "tg_chats_list", "args": {}})
    assert listed["error"]["code"] == code
    assert fake_gateway.calls == []
    assert dialog.opened == []
    assert broker.gate.open_count() == 0


@pytest.mark.parametrize(
    ("args", "script", "code"),
    [
        ({**SEND_ARGS, "chat": "@alice"}, None, "invalid_arguments"),
        ({**SEND_ARGS, "approval_id": "abc"}, None, "invalid_arguments"),
        ({**SEND_ARGS, "text": 1.5}, None, "invalid_arguments"),
        ({**SEND_ARGS, "ask_again": "yes"}, None, "invalid_arguments"),
        ({**SEND_ARGS, "chat": 99999}, None, "not_found"),
        (SEND_ARGS, ChatNotFound(), "not_found"),
        (SEND_ARGS, NotAuthorized(), "no_session"),
        (SEND_ARGS, TelegramError("RPC_FAILED"), "telegram_error"),
        (SEND_ARGS, GatewayTimeout(), "telegram_timeout"),
        (SEND_ARGS, FloodWait(42), "flood_wait"),
    ],
)
@pytest.mark.usefixtures("logged_in")
async def test_any_failure_while_describing_refuses_and_shows_nothing(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
    args: dict[str, Any],
    script: Exception | None,
    code: str,
) -> None:
    broker = await start_broker()
    if script is not None:
        fake_gateway.script("resolve_chat", error=script)  # type: ignore[arg-type]
    refused = await call(await RawClient.connect(paths), args)
    assert refused["error"]["code"] == code
    assert refused["error"]["message"]
    assert dialog.opened == []
    assert broker.gate.open_count() == 0
    assert fake_gateway.sent == []


@pytest.mark.usefixtures("logged_in")
async def test_describing_shares_one_ten_second_budget_for_telegram(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
) -> None:
    broker = await start_broker(check_budget=0.3)
    fake_gateway.script("resolve_chat", hang=True)
    started = time.monotonic()
    refused = await call(await RawClient.connect(paths))
    assert time.monotonic() - started < 2
    assert refused["error"]["code"] == "telegram_timeout"
    assert dialog.opened == []
    assert broker.gate.open_count() == 0


def test_the_default_check_budget_is_ten_seconds(paths: FixedPaths) -> None:
    broker = Broker(paths, gateway_factory=lambda s, i, h: FakeGateway())
    assert broker.check_budget == 10.0


@pytest.mark.usefixtures("logged_in")
async def test_a_client_that_is_not_claude_code_cannot_write(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
) -> None:
    await start_broker()
    other = await RawClient.connect(paths, client_name="some-other-client")
    refused = await call(other)
    assert refused["error"]["code"] == "unsupported_client"
    listed = await other.result("tool.call", {"tool": "tg_chats_list", "args": {}})
    assert listed["ok"] is True
    assert dialog.opened == []
    assert fake_gateway.sent == []


# NFR2.3: after the Allow, nothing is resent ------------------------------------------------------


@pytest.mark.parametrize(
    ("script", "code"),
    [
        ({"error": TelegramError("CHAT_WRITE_FORBIDDEN")}, "telegram_error"),
        ({"drop_after_send": True}, "outcome_unknown"),
        ({"error": OutcomeUnknown()}, "outcome_unknown"),
        ({"error": ChatNotFound()}, "not_found"),
        ({"error": RuntimeError("bug")}, "outcome_unknown"),
        ({"error": FloodWait(5)}, "flood_wait"),
    ],
)
async def test_a_failure_after_the_allow_is_never_resent(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    logged_in: StoredSession,
    dialog: FakeDialog,
    script: dict[str, Any],
    code: str,
) -> None:
    await start_broker()
    fake_gateway.script("send_text", **script)
    dialog.then("allow")
    server = await RawClient.connect(paths)
    failed = await call(server)
    assert failed["error"]["code"] == code
    assert (await call(server))["error"]["code"] == "declined"  # a new dialog, denied
    assert fake_gateway.call_names().count("send_text") == 1


# NFR2.5: a restart forgets every approval and outcome ------------------------------------------


async def test_a_restarted_broker_forgets_remembered_outcomes(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    logged_in: StoredSession,
    dialog: FakeDialog,
) -> None:
    first = await start_broker()
    assert (await call(await RawClient.connect(paths)))["error"]["code"] == "declined"
    await first.stop()
    await start_broker()
    dialog.then("allow")
    assert (await call(await RawClient.connect(paths)))["ok"] is True
    assert len(dialog.opened) == 2


@pytest.mark.usefixtures("logged_in")
async def test_a_stopping_broker_closes_its_dialog_and_sends_nothing(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    dialog: FakeDialog,
) -> None:
    broker = await start_broker()
    dialog.then("manual")
    start_call(await RawClient.connect(paths))
    await until(lambda: len(dialog.opened) == 1)
    await broker.stop()
    assert dialog.last.closed
    assert fake_gateway.sent == []


# Every other branch -------------------------------------------------------------------------


@pytest.mark.usefixtures("logged_in")
async def test_malformed_calls_and_unknown_tools_are_answered(
    start_broker: Callable[..., Any], paths: FixedPaths, dialog: FakeDialog
) -> None:
    await start_broker()
    server = await RawClient.connect(paths)
    no_name = await server.result("tool.call", {"tool": 7, "args": {}})
    assert no_name["error"]["code"] == "invalid_arguments"
    unknown = await server.result("tool.call", {"tool": "tg_mystery_delete", "args": {}})
    assert unknown["error"]["code"] == "not_found"
    malformed = await server.result("tool.call", {"tool": SEND, "args": "chat=1"})
    assert malformed["error"]["code"] == "invalid_arguments"
    assert dialog.opened == []


@pytest.mark.usefixtures("logged_in")
async def test_an_unexpected_error_inside_the_broker_refuses(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    monkeypatch: pytest.MonkeyPatch,
    dialog: FakeDialog,
) -> None:
    broker = await start_broker()

    def explode(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(broker.gate, "check", explode)
    answer = await call(await RawClient.connect(paths))
    assert answer["ok"] is False
    assert "RuntimeError" in paths.diagnostics.read_text()
    assert dialog.opened == []


@pytest.mark.parametrize(
    ("script", "code", "retry_after"),
    [
        (GatewayTimeout(), "telegram_timeout", None),
        # A read waits out a flood wait of 30 s or less; a longer one is answered at once.
        (FloodWait(31), "flood_wait", 31),
        (NotAuthorized(), "no_session", None),
        (RuntimeError("bug"), "telegram_error", None),
    ],
)
@pytest.mark.usefixtures("logged_in")
async def test_read_failures_are_mapped_to_their_codes(
    start_broker: Callable[..., Any],
    paths: FixedPaths,
    fake_gateway: FakeGateway,
    script: Exception,
    code: str,
    retry_after: int | None,
) -> None:
    await start_broker()
    fake_gateway.script("list_chats", error=script)  # type: ignore[arg-type]
    server = await RawClient.connect(paths)
    failed = await server.result("tool.call", {"tool": "tg_chats_list", "args": {}})
    assert failed["error"]["code"] == code
    assert failed["error"].get("retry_after") == retry_after


@pytest.mark.usefixtures("logged_in")
async def test_an_overlong_line_closes_the_connection(
    start_broker: Callable[..., Any], paths: FixedPaths
) -> None:
    await start_broker()
    server = await RawClient.connect(paths)
    server.writer.write(b"x" * (2**20 + 10))
    await server.writer.drain()
    assert await asyncio.wait_for(server.reader.read(), 5) == b""
