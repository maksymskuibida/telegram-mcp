"""The ConfirmationQueue, written before the code (team Testing Posture: confirmation logic is
test-first).

Covers FR1.6 (one dialog at a time, in arrival order), FR1.6.1 (the live waiting count),
FR1.6.2 (Deny all), FR1.6.3 (at most 10 open), FR1.6.4 (dropping what its caller can no longer
receive), FR1.7 (no dialog can be shown) and NFR2 (the 120 s limit, cut to 10 s before the
client's own, and refusing under a 40 s client limit). The dialog is the FakeDialog and time a
clock the test moves; nothing sleeps and no window is shown."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from support.dialogs import FakeDialog
from telegram_mcp.confirm.dialog import DialogContent
from telegram_mcp.confirm.queue import (
    DIALOG_LIMIT_SECONDS,
    MAX_OPEN,
    ConfirmationQueue,
    DialogRefused,
    DialogRequest,
    DialogResult,
    dialog_limit,
)
from telegram_mcp.consent import TOO_MANY_MESSAGE

START = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


class StepClock:
    """A clock only the test moves; the queue's sleep just yields."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)


class Caller:
    """One write call waiting for its dialog: its connection can close."""

    def __init__(self) -> None:
        self.connected = True

    def is_open(self) -> bool:
        return self.connected


@pytest.fixture
def clock() -> StepClock:
    return StepClock()


@pytest.fixture
def fake() -> FakeDialog:
    return FakeDialog(default="manual")


@pytest.fixture
async def queue(fake: FakeDialog, clock: StepClock) -> Any:
    made = ConfirmationQueue(fake, clock=clock, sleep=clock.sleep)
    yield made
    await made.close()


async def turns(count: int = 30) -> None:
    for _ in range(count):
        await asyncio.sleep(0)


def request(
    clock: StepClock, title: str, *, client_limit: float = 100_000.0, caller: Caller | None = None
) -> DialogRequest:
    return DialogRequest(
        content=DialogContent(title=title, lines=(f"{title} text",)),
        arrived_at=clock(),
        client_limit=client_limit,
        is_open=(caller or Caller()).is_open,
    )


Ask = Callable[..., "asyncio.Task[DialogResult]"]


@pytest.fixture
def ask(queue: ConfirmationQueue, clock: StepClock) -> Ask:
    def start(title: str, **options: Any) -> asyncio.Task[DialogResult]:
        coroutine: Coroutine[Any, Any, DialogResult] = queue.ask(request(clock, title, **options))
        return asyncio.get_running_loop().create_task(coroutine)

    return start


# FR1.6: one dialog at a time, first come first served ------------------------------------------


async def test_one_dialog_at_a_time_in_arrival_order(fake: FakeDialog, ask: Ask) -> None:
    calls = [ask(title) for title in ("first", "second", "third")]
    await turns()
    assert [d.title for d in fake.opened] == ["first"]
    fake.last.respond("allow")
    await turns()
    assert [d.title for d in fake.opened] == ["first", "second"]
    assert fake.opened[0].closed
    fake.last.respond("deny")
    await turns()
    fake.last.respond("allow")
    results = await asyncio.gather(*calls)
    assert results == [DialogResult.ALLOW, DialogResult.DENY, DialogResult.ALLOW]
    assert [d.title for d in fake.opened] == ["first", "second", "third"]
    assert all(d.closed for d in fake.opened)


async def test_the_dialog_shows_the_text_it_was_given(fake: FakeDialog, ask: Ask) -> None:
    call = ask("Send this message?")
    await turns()
    assert fake.last.content == DialogContent("Send this message?", ("Send this message? text",))
    fake.last.respond("deny")
    assert await call is DialogResult.DENY


# FR1.6.1: the waiting count, updated while the dialog is open ------------------------------------


async def test_the_waiting_count_follows_every_change(
    fake: FakeDialog, ask: Ask, queue: ConfirmationQueue
) -> None:
    first = ask("first")
    await turns()
    assert fake.last.counts == [0]
    second = ask("second")
    await turns()
    third = ask("third")
    await turns()
    assert fake.opened[0].counts == [0, 1, 2]
    assert queue.waiting == 2
    second.cancel()  # its caller went away
    await turns()
    assert fake.opened[0].counts == [0, 1, 2, 1]
    fake.opened[0].respond("allow")
    await turns()
    assert fake.last.title == "third"
    assert fake.last.counts == [0]
    fake.last.respond("deny")
    assert await first is DialogResult.ALLOW
    assert await third is DialogResult.DENY


async def test_a_dialog_opens_with_the_count_waiting_behind_it(fake: FakeDialog, ask: Ask) -> None:
    calls = [ask(f"n{number}") for number in range(4)]
    await turns()
    assert fake.last.counts == [3]
    fake.last.respond("allow")
    await turns()
    assert fake.last.counts[0] == 2
    for call in calls[1:]:
        call.cancel()
    await turns()


# FR1.6.2: Deny all ------------------------------------------------------------------------------


async def test_deny_all_covers_the_dialog_and_every_write_waiting_behind_it(
    fake: FakeDialog, ask: Ask
) -> None:
    calls = [ask(title) for title in ("a", "b", "c", "d")]
    await turns()
    assert fake.last.waiting == 3
    fake.last.respond("deny_all")
    results = await asyncio.gather(*calls)
    assert results == [DialogResult.DENY_ALL] * 4
    assert [d.title for d in fake.opened] == ["a"]
    later = ask("e")  # arrived after the press: its own dialog
    await turns()
    assert fake.last.title == "e"
    fake.last.respond("deny")
    assert await later is DialogResult.DENY


async def test_deny_all_covers_only_the_writes_the_dialog_counted(
    fake: FakeDialog, ask: Ask
) -> None:
    a, b = ask("a"), ask("b")
    await turns()
    c = ask("c")  # arrives while the person is already pressing Deny all at "1 more waiting"
    await turns()
    fake.last.respond("deny_all", waiting=1)
    assert await a is DialogResult.DENY_ALL
    assert await b is DialogResult.DENY_ALL
    await turns()
    assert fake.last.title == "c"
    fake.last.respond("allow")
    assert await c is DialogResult.ALLOW


# FR1.6.3: at most 10 open -----------------------------------------------------------------------


async def test_an_eleventh_request_is_refused_at_once(
    fake: FakeDialog, ask: Ask, queue: ConfirmationQueue, clock: StepClock
) -> None:
    calls = [ask(f"n{number}") for number in range(MAX_OPEN)]
    await turns()
    assert MAX_OPEN == 10
    assert queue.open_count == 10
    with pytest.raises(DialogRefused) as refused:
        await queue.ask(request(clock, "one too many"))
    assert refused.value.reason == "full"
    assert refused.value.message == TOO_MANY_MESSAGE
    assert len(fake.opened) == 1
    assert fake.last.counts == [9]
    fake.last.respond("deny_all")
    await asyncio.gather(*calls)
    assert queue.open_count == 0


# FR1.6.4: what the caller can no longer receive is dropped ---------------------------------


async def test_a_waiting_write_is_dropped_when_its_caller_is_10_s_from_its_limit(
    fake: FakeDialog, ask: Ask, clock: StepClock
) -> None:
    first = ask("first")
    late = ask("late", client_limit=60)
    await turns()
    assert fake.last.waiting == 1
    clock.advance(49)
    await turns()
    assert not late.done()
    clock.advance(1)  # 10 s left of the caller's 60 s
    await turns()
    assert await late is DialogResult.DROPPED
    assert fake.opened[0].counts == [1, 0]
    fake.opened[0].respond("allow")
    assert await first is DialogResult.ALLOW
    assert [d.title for d in fake.opened] == ["first"]  # "late" never got a dialog


async def test_a_write_whose_turn_comes_too_late_gets_no_dialog(
    fake: FakeDialog, ask: Ask, clock: StepClock
) -> None:
    first = ask("first")
    late = ask("late", client_limit=60)
    await turns()
    clock.advance(50)
    fake.opened[0].respond("allow")  # answered in the same moment the late one ran out
    assert await first is DialogResult.ALLOW
    assert await late is DialogResult.DROPPED
    assert [d.title for d in fake.opened] == ["first"]


async def test_a_waiting_write_whose_caller_closed_is_dropped(fake: FakeDialog, ask: Ask) -> None:
    caller = Caller()
    first = ask("first")
    gone = ask("gone", caller=caller)
    await turns()
    caller.connected = False
    await turns()
    assert await gone is DialogResult.DROPPED
    assert fake.opened[0].counts == [1, 0]
    fake.opened[0].respond("deny")
    assert await first is DialogResult.DENY


async def test_a_dialog_whose_caller_left_is_closed_and_cannot_allow(
    fake: FakeDialog, ask: Ask
) -> None:
    caller = Caller()
    call = ask("send", caller=caller)
    await turns()
    caller.connected = False
    await turns()
    assert await call is DialogResult.DROPPED
    assert fake.last.closed


async def test_an_allow_pressed_after_the_caller_left_is_dropped(
    fake: FakeDialog, ask: Ask
) -> None:
    caller = Caller()
    call = ask("send", caller=caller)
    await turns()
    caller.connected = False
    fake.last.respond("allow")
    assert await call is DialogResult.DROPPED


async def test_a_cancelled_caller_closes_its_dialog(fake: FakeDialog, ask: Ask) -> None:
    call = ask("send")
    await turns()
    call.cancel()
    await turns()
    assert fake.last.closed


# NFR2: the time limit -----------------------------------------------------------------------


async def test_an_unanswered_dialog_gives_up_after_120_s(
    fake: FakeDialog, ask: Ask, clock: StepClock
) -> None:
    assert DIALOG_LIMIT_SECONDS == 120
    call = ask("send")
    await turns()
    clock.advance(118)
    await turns()
    assert not call.done()
    clock.advance(4)
    assert await call is DialogResult.TIMED_OUT
    assert fake.last.closed


def test_the_dialog_limit_stays_10_s_under_the_clients_limit() -> None:
    assert dialog_limit(100_000) == 120
    assert dialog_limit(130) == 120
    assert dialog_limit(100) == 90
    assert dialog_limit(40) == 30


async def test_under_a_100_s_client_limit_the_dialog_gives_up_at_90_s(
    fake: FakeDialog, ask: Ask, clock: StepClock
) -> None:
    call = ask("send", client_limit=100)
    await turns()
    clock.advance(88)
    await turns()
    assert not call.done()
    clock.advance(4)
    assert await call is DialogResult.TIMED_OUT


async def test_the_limit_starts_when_the_dialog_appears(
    fake: FakeDialog, ask: Ask, clock: StepClock
) -> None:
    first = ask("first")
    second = ask("second")
    await turns()
    clock.advance(100)
    fake.last.respond("allow")
    assert await first is DialogResult.ALLOW
    await turns()
    assert fake.last.title == "second"
    clock.advance(118)
    await turns()
    assert not second.done()
    clock.advance(4)
    assert await second is DialogResult.TIMED_OUT


async def test_a_client_limit_under_40_s_refuses_every_write_without_a_dialog(
    fake: FakeDialog, queue: ConfirmationQueue, clock: StepClock
) -> None:
    with pytest.raises(DialogRefused) as refused:
        await queue.ask(request(clock, "send", client_limit=39))
    assert refused.value.reason == "client_limit"
    assert "39 s" in refused.value.message
    assert "MCP_TOOL_TIMEOUT" in refused.value.message
    assert fake.opened == []


async def test_a_client_limit_of_40_s_still_shows_the_dialog(
    fake: FakeDialog, ask: Ask, clock: StepClock
) -> None:
    call = ask("send", client_limit=40)
    await turns()
    assert fake.last.title == "send"
    clock.advance(31)
    assert await call is DialogResult.TIMED_OUT


# FR1.7: no dialog can be shown ------------------------------------------------------------------


async def test_a_dialog_that_cannot_be_shown_refuses_and_the_next_one_still_shows(
    fake: FakeDialog, ask: Ask
) -> None:
    fake.then("unavailable")
    first, second = ask("first"), ask("second")
    assert await first is DialogResult.UNAVAILABLE
    await turns()
    assert fake.last.title == "second"
    fake.last.respond("allow")
    assert await second is DialogResult.ALLOW


async def test_a_dialog_that_goes_away_without_an_answer_refuses(
    fake: FakeDialog, ask: Ask
) -> None:
    fake.then("fail")
    assert await ask("send") is DialogResult.UNAVAILABLE
    assert fake.last.closed


# Logout and stop -------------------------------------------------------------------------------


async def test_drop_all_closes_the_dialog_and_drops_every_waiting_write(
    fake: FakeDialog, ask: Ask, queue: ConfirmationQueue
) -> None:
    calls = [ask("a"), ask("b")]
    await turns()
    queue.drop_all()
    assert await asyncio.gather(*calls) == [DialogResult.DROPPED, DialogResult.DROPPED]
    await turns()
    assert fake.last.closed
    assert [d.title for d in fake.opened] == ["a"]
    assert queue.open_count == 0


async def test_a_closed_queue_drops_new_requests(
    fake: FakeDialog, queue: ConfirmationQueue, clock: StepClock
) -> None:
    await queue.close()
    assert await queue.ask(request(clock, "late")) is DialogResult.DROPPED
    assert fake.opened == []
