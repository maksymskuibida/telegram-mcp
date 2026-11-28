"""BrokerClient: finding or starting the broker, the single retry, the time limits
(BR2.2, BR2.4, BR2.5, NFR11.7, NFR11.9, the ten-callers case of FR2.3)."""

from __future__ import annotations

import asyncio
import os
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from support import asking
from support.brokers import make_broker, running_broker, save_fake_session, subprocess_brokers
from support.dialogs import FakeDialog
from support.rpc import RawClient
from support.samples import ALICE
from telegram_mcp.broker import jsonrpc
from telegram_mcp.broker.client import (
    BrokerClient,
    BrokerUnavailable,
    RequestLost,
    Timeouts,
    spawn_broker,
)
from telegram_mcp.broker.lock import BrokerLock, LockState
from telegram_mcp.broker.server import Broker, BrokerStartError, default_dialog
from telegram_mcp.gateway.fake import FakeGateway
from telegram_mcp.paths import FixedPaths

__all__ = ["subprocess_brokers"]

REAL_DEFAULT_DIALOG = default_dialog
"""Taken at import, before conftest's ``dialog`` fixture puts the stand-in in its place."""

FAST = Timeouts(hello=1, answer=1, call=0.3, write=0.3, start=0.5)
SEND = "tg_messages_send"


@pytest.fixture
def paths(home: Path) -> FixedPaths:
    return FixedPaths.from_home(home)


def never_spawn() -> None:
    pytest.fail("the client must not start a broker here")


async def test_a_free_lock_makes_the_client_start_a_broker(
    paths: FixedPaths, fake_gateway: FakeGateway
) -> None:
    save_fake_session()
    started: list[Broker] = []

    def spawn() -> None:
        broker = make_broker(paths, fake_gateway)
        started.append(broker)
        asyncio.get_running_loop().create_task(broker.start())

    client = BrokerClient(paths, "mcp-server", client_name="claude-code", spawn=spawn)
    try:
        result = await client.tool_call("tg_chats_list", {})
        assert result["ok"] is True
        assert len(started) == 1
        assert client.broker_pid == os.getpid()
    finally:
        await client.close()
        for broker in started:
            await broker.stop()


async def test_a_socket_left_by_a_dead_broker_is_not_taken_as_live(
    paths: FixedPaths, fake_gateway: FakeGateway
) -> None:
    # A killed broker leaves broker.sock and broker.secret behind with its lock free.
    save_fake_session()
    paths.data_dir.mkdir(parents=True, mode=0o700)
    paths.socket.write_text("")
    paths.secret.write_text("stale")
    started: list[Broker] = []

    def spawn() -> None:
        broker = make_broker(paths, fake_gateway)
        started.append(broker)
        asyncio.get_running_loop().create_task(broker.start())

    client = BrokerClient(paths, "mcp-server", client_name="claude-code", spawn=spawn)
    try:
        result = await client.tool_call("tg_chats_list", {})
        assert result["ok"] is True
        assert len(started) == 1
    finally:
        await client.close()
        for broker in started:
            await broker.stop()


@pytest.mark.parametrize(
    ("fake_gateway_env", "home", "stand_in"),
    [
        (None, "/private/tmp/tgmtest", False),  # a stand-in only with the fake gateway
        ("1", "/tmp/../Users/nobody", False),  # and only in a temporary home
        ("1", "/private/tmp/tgmtest", True),
    ],
)
def test_a_stand_in_dialog_needs_the_fake_gateway_in_a_temporary_home(
    monkeypatch: pytest.MonkeyPatch, fake_gateway_env: str | None, home: str, stand_in: bool
) -> None:
    # A stand-in dialog that allows could send real messages; with the fake gateway it
    # never reaches Telegram, so only then may a test script replace the window.
    from telegram_mcp.broker.server import FAKE_GATEWAY_ENV, TEST_DIALOG_ENV
    from telegram_mcp.confirm.dialog import WindowDialog

    if fake_gateway_env is None:
        monkeypatch.delenv(FAKE_GATEWAY_ENV, raising=False)
    else:
        monkeypatch.setenv(FAKE_GATEWAY_ENV, fake_gateway_env)
    monkeypatch.setenv(TEST_DIALOG_ENV, "/private/tmp/tgmtest/helper.py")
    dialog = REAL_DEFAULT_DIALOG(FixedPaths.from_home(Path(home)))
    assert isinstance(dialog, WindowDialog)
    if stand_in:
        assert dialog.command == [sys.executable, "/private/tmp/tgmtest/helper.py"]
    else:
        assert dialog.command == [sys.executable, "-m", "telegram_mcp.confirm.window"]


def test_the_fake_gateway_switch_needs_a_real_temporary_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from telegram_mcp.broker.server import FAKE_GATEWAY_ENV, default_gateway_factory

    monkeypatch.setenv(FAKE_GATEWAY_ENV, "1")
    escaping = FixedPaths.from_home(Path("/tmp/../Users/nobody"))
    factory = default_gateway_factory(escaping)
    gateway = factory("", 1, "0" * 32)
    assert type(gateway).__name__ == "TelethonGateway"


async def test_a_running_lock_makes_the_client_wait_for_the_socket(
    paths: FixedPaths, fake_gateway: FakeGateway
) -> None:
    paths.data_dir.mkdir(parents=True, mode=0o700)
    starting = BrokerLock(paths.lock)
    assert starting.try_hold(LockState.RUNNING)
    broker = make_broker(paths, fake_gateway)

    async def finish_starting() -> None:
        await asyncio.sleep(0.2)
        starting.release()
        await broker.start()

    task = asyncio.create_task(finish_starting())
    client = BrokerClient(paths, "mcp-server", client_name="claude-code", spawn=never_spawn)
    try:
        assert await client.tool_call("tg_chats_list", {}) == {
            "ok": False,
            "error": {
                "code": "no_session",
                "message": "Not logged in: run `telegram-mcp login` in a terminal.",
            },
        }
    finally:
        await task
        await client.close()
        await broker.stop()


async def test_a_login_in_progress_is_reported_and_nothing_starts(paths: FixedPaths) -> None:
    paths.data_dir.mkdir(parents=True, mode=0o700)
    login = BrokerLock(paths.lock)
    assert login.try_hold(LockState.LOGIN)
    client = BrokerClient(paths, "mcp-server", client_name="claude-code", spawn=never_spawn)
    try:
        result = await client.tool_call(SEND, {"chat": 1, "text": "x"})
        assert result["error"]["code"] == "login_in_progress"
        with pytest.raises(BrokerUnavailable) as refused:
            await client.stop_broker()
        assert refused.value.code == "login_in_progress"
    finally:
        login.release()


async def test_the_client_starts_a_broker_once_then_gives_up(paths: FixedPaths) -> None:
    spawned: list[int] = []
    client = BrokerClient(paths, "cli", spawn=lambda: spawned.append(1), timeouts=FAST)
    started = time.monotonic()
    with pytest.raises(BrokerUnavailable, match="did not start"):
        await client.stop_broker()
    assert spawned == [1]
    assert time.monotonic() - started < 2


async def fake_broker(
    paths: FixedPaths, on_request: Callable[[str], bytes | None]
) -> tuple[asyncio.Server, list[str]]:
    """A stand-in broker: accepts hello, then answers each request with ``on_request``."""
    paths.data_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    paths.secret.write_text("s" * 64)
    seen: list[str] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while line := await reader.readline():
            request = jsonrpc.parse_request(line)
            seen.append(request.method)
            if request.method == "hello":
                writer.write(jsonrpc.result_message(request.id, {"pid": 1}))
                continue
            reply = on_request(request.method)
            if reply is None:
                writer.close()
                return
            writer.write(reply)

    server = await asyncio.start_unix_server(serve, path=str(paths.socket))
    return server, seen


@pytest.mark.parametrize(
    ("tool", "code"), [(SEND, "outcome_unknown"), ("tg_chats_list", "telegram_error")]
)
async def test_a_request_lost_after_writing_is_never_retried(
    paths: FixedPaths, tool: str, code: str
) -> None:
    server, seen = await fake_broker(paths, lambda method: None)
    client = BrokerClient(paths, "mcp-server", client_name="claude-code", spawn=never_spawn)
    try:
        result = await client.tool_call(tool, {"chat": 1, "text": "x"})
        assert result["error"]["code"] == code
        assert seen.count("tool.call") == 1
    finally:
        server.close()
        await client.close()


@pytest.mark.parametrize(
    ("tool", "code"), [(SEND, "outcome_unknown"), ("tg_chats_list", "telegram_timeout")]
)
async def test_callers_bound_their_waits(paths: FixedPaths, tool: str, code: str) -> None:
    server, _ = await fake_broker(paths, lambda method: b"")
    client = BrokerClient(
        paths, "mcp-server", client_name="claude-code", spawn=never_spawn, timeouts=FAST
    )
    try:
        started = time.monotonic()
        result = await client.tool_call(tool, {"chat": 1, "text": "x"})
        assert result["error"]["code"] == code
        assert time.monotonic() - started < 1
        with pytest.raises(RequestLost):
            await client.stop_broker()
    finally:
        server.close()
        await client.close()


def test_the_default_time_limits_match_the_contract() -> None:
    # A write waits up to 120 s for the person's dialog, then runs like any other call.
    assert Timeouts() == Timeouts(hello=5, answer=5, call=75, write=200, start=5)


async def test_the_client_limit_is_told_to_the_broker_at_hello(paths: FixedPaths) -> None:
    hellos: list[dict[str, Any]] = []
    paths.data_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    paths.secret.write_text("s" * 64)

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while line := await reader.readline():
            request = jsonrpc.parse_request(line)
            if request.method == "hello":
                hellos.append(request.params)
            writer.write(jsonrpc.result_message(request.id, {"pid": 1, "ok": True}))

    server = await asyncio.start_unix_server(serve, path=str(paths.socket))
    try:
        for limit in (None, 90_000):
            client = BrokerClient(paths, "mcp-server", spawn=never_spawn, client_limit_ms=limit)
            await client.stop_broker()
            await client.close()
    finally:
        server.close()
    assert "client_limit_ms" not in hellos[0]
    assert hellos[1]["client_limit_ms"] == 90_000


async def test_a_cancelled_write_closes_its_dialog_and_the_next_call_reconnects(
    paths: FixedPaths, fake_gateway: FakeGateway, dialog: FakeDialog
) -> None:
    # FR1.6.4: the AI client gave up on the call; its dialog closes and nothing is sent.
    save_fake_session()
    async with running_broker(paths, fake_gateway) as broker:
        client = BrokerClient(paths, "mcp-server", client_name="claude-code", spawn=never_spawn)
        dialog.then("manual")
        call = asyncio.ensure_future(client.tool_call(SEND, {"chat": ALICE.id, "text": "x"}))
        for _ in range(400):
            if dialog.opened:
                break
            await asyncio.sleep(0.005)
        call.cancel()
        for _ in range(400):
            if dialog.last.closed and broker.gate.open_count() == 0:
                break
            await asyncio.sleep(0.005)
        assert dialog.last.closed
        assert broker.session_count() == 0
        dialog.last.respond("allow")  # too late
        assert (await client.tool_call("tg_chats_list", {}))["ok"] is True
        assert fake_gateway.sent == []
        await client.close()


async def test_a_kept_connection_reconnects_after_the_broker_restarts(
    paths: FixedPaths, fake_gateway: FakeGateway
) -> None:
    save_fake_session()
    client = BrokerClient(paths, "mcp-server", client_name="claude-code", spawn=never_spawn)
    try:
        async with running_broker(paths, fake_gateway):
            assert (await client.tool_call("tg_chats_list", {}))["ok"] is True
        async with running_broker(paths, fake_gateway):
            assert (await client.tool_call("tg_chats_list", {}))["ok"] is True
    finally:
        await client.close()


async def test_a_dialog_opens_and_is_answered_while_a_send_waits_on_telegram(
    paths: FixedPaths, fake_gateway: FakeGateway, dialog: FakeDialog
) -> None:
    """NFR11.9: a second write's dialog is shown and answered while the first send waits."""
    save_fake_session()
    async with running_broker(paths, fake_gateway):
        fake_gateway.script("send_text", hang=True)
        dialog.then("allow")
        server = await RawClient.connect(paths)
        first = {"chat": ALICE.id, "text": "first"}
        waiting = asyncio.create_task(server.call("tool.call", {"tool": SEND, "args": first}))
        await asyncio.sleep(0.05)
        started = time.monotonic()
        asked = await asking.ask(paths, SEND, {"chat": ALICE.id, "text": "second"})
        assert asking.press(asked) == "confirmed"
        assert time.monotonic() - started < 1
        assert not waiting.done()
        waiting.cancel()


async def test_per_call_overhead_over_one_kept_connection(
    paths: FixedPaths, fake_gateway: FakeGateway
) -> None:
    """NFR11.7: reported, not gated (the bound here only catches a broken connection reuse)."""
    save_fake_session()
    async with running_broker(paths, fake_gateway):
        client = BrokerClient(paths, "mcp-server", client_name="claude-code", spawn=never_spawn)
        await client.tool_call("tg_chats_list", {})
        timings = []
        for _ in range(30):
            started = time.perf_counter()
            await client.tool_call("tg_chats_list", {"limit": 1})
            timings.append(time.perf_counter() - started)
        await client.close()
    median_ms = statistics.median(timings) * 1000
    print(f"NFR11.7 per-call overhead: median {median_ms:.2f} ms over 30 calls")
    assert median_ms < 50


@pytest.mark.usefixtures("subprocess_brokers")
async def test_ten_callers_at_once_yield_one_broker(paths: FixedPaths) -> None:
    clients = [BrokerClient(paths, "cli", spawn=spawn_broker) for _ in range(10)]
    try:
        results = await asyncio.gather(
            *(client.request("broker.status", {}, 5) for client in clients)
        )
        # Command connections are not Claude Code sessions, so none is counted.
        assert all(result["clients"] == 0 for result in results)
        pids = {client.broker_pid for client in clients}
        assert len(pids) == 1
        assert pids != {os.getpid()}
    finally:
        for client in clients:
            await client.close()


# Across an idle stop, a start race and a secret rotation -----------------------------------


def in_process_spawner(
    paths: FixedPaths, fake_gateway: FakeGateway
) -> tuple[Callable[[], None], list[Broker], list[asyncio.Task[None]]]:
    """A spawn that starts an in-process broker; losing brokers fail their start."""
    started: list[Broker] = []
    tasks: list[asyncio.Task[None]] = []

    def spawn() -> None:
        broker = make_broker(paths, fake_gateway)
        started.append(broker)
        tasks.append(asyncio.get_running_loop().create_task(broker.start()))

    return spawn, started, tasks


async def test_a_call_made_as_an_idle_stop_begins_reaches_a_new_broker(
    paths: FixedPaths, fake_gateway: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_fake_session()
    stopping = make_broker(paths, fake_gateway)
    await stopping.start()
    leave_telegram = stopping.link.close

    async def slow_disconnect(limit: float = 2.0) -> None:
        await asyncio.sleep(0.3)  # the lock stays held while Telegram is being left
        await leave_telegram(limit)

    monkeypatch.setattr(stopping.link, "close", slow_disconnect)
    spawn, started, _ = in_process_spawner(paths, fake_gateway)
    client = BrokerClient(paths, "mcp-server", client_name="claude-code", spawn=spawn)
    stop = asyncio.create_task(stopping.stop("idle stop after 10 minutes with no request"))
    await asyncio.sleep(0.05)
    try:
        assert not paths.socket.exists()
        assert (await client.tool_call("tg_chats_list", {}))["ok"] is True
        assert len(started) == 1
        await stop
    finally:
        await client.close()
        for broker in started:
            await broker.stop()


async def test_two_callers_starting_at_once_leave_one_broker_serving_both(
    paths: FixedPaths, fake_gateway: FakeGateway
) -> None:
    save_fake_session()
    spawn, started, tasks = in_process_spawner(paths, fake_gateway)
    first = BrokerClient(paths, "mcp-server", client_name="claude-code", spawn=spawn)
    second = BrokerClient(paths, "mcp-server", client_name="claude-code", spawn=spawn)
    try:
        results = await asyncio.gather(
            first.tool_call("tg_chats_list", {}), second.tool_call("tg_chats_list", {})
        )
        assert all(result["ok"] for result in results)
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        assert sum(1 for outcome in outcomes if outcome is None) == 1
        assert all(
            isinstance(outcome, BrokerStartError) for outcome in outcomes if outcome is not None
        )
        assert fake_gateway.call_names().count("connect") == 1
    finally:
        await first.close()
        await second.close()
        for broker in started:
            await broker.stop()


def rotate_before_hellos(broker: Broker, monkeypatch: pytest.MonkeyPatch, times: int) -> None:
    """Make the broker replace its secret just before each of the next ``times`` hellos, as
    when a caller read the file a moment before an hourly rotation."""
    original = broker._hello
    left = [times]

    def hello(connection: Any, request: Any) -> tuple[bytes, bool]:
        if left[0] > 0:
            left[0] -= 1
            broker.secret_rotation = 0
            broker.rotate_secret_if_due()
        return original(connection, request)

    monkeypatch.setattr(broker, "_hello", hello)


async def test_a_hello_refused_for_its_secret_is_sent_once_more_with_the_file_read_again(
    paths: FixedPaths, fake_gateway: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_fake_session()
    async with running_broker(paths, fake_gateway) as broker:
        rotate_before_hellos(broker, monkeypatch, times=1)
        client = BrokerClient(paths, "mcp-server", client_name="claude-code", spawn=never_spawn)
        try:
            assert (await client.tool_call("tg_chats_list", {}))["ok"] is True
            assert fake_gateway.call_names().count("list_chats") == 1
        finally:
            await client.close()


async def test_a_second_secret_refusal_fails_the_call_without_sending_it(
    paths: FixedPaths, fake_gateway: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_fake_session()
    async with running_broker(paths, fake_gateway) as broker:
        rotate_before_hellos(broker, monkeypatch, times=2)
        client = BrokerClient(paths, "mcp-server", client_name="claude-code", spawn=never_spawn)
        try:
            result = await client.tool_call(SEND, {"chat": ALICE.id, "text": "never sent"})
            assert result["error"] == {
                "code": "telegram_error",
                "message": "The background process refused the connection; try again.",
            }
            assert "send_text" not in fake_gateway.call_names()
        finally:
            await client.close()
