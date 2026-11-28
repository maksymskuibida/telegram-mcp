"""The ConfirmationQueue: the broker shows one confirmation dialog at a time (FR1.6 to FR1.6.4,
FR1.7, NFR2).

Writes are asked in the order their calls reached the broker. At most ten are open at once,
the dialog on screen and nine waiting; an eleventh is refused at once. The dialog on screen is
told every change of the number waiting behind it. Deny all answers that dialog and every write
it counted as waiting when the button was pressed.

A dialog left unanswered gives up after 120 s, counted from when it appears, and always at
least 10 s before the caller's own tool-call limit ends, so the caller still receives the
answer. A waiting write whose caller has left, or whose caller's limit is 10 s away, is dropped
with no dialog; a dialog whose caller leaves is closed, and an Allow pressed after that is never
returned as an Allow. Under a client limit of 40 s nothing is asked at all: that would leave
less than 30 s to read a dialog.

Time comes from the injected clock and the waiting is done with the injected sleep, so tests
move time instead of waiting for it."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

from telegram_mcp.confirm.dialog import (
    ConfirmationDialog,
    DialogAnswer,
    DialogContent,
    DialogUnavailable,
    OpenDialog,
)
from telegram_mcp.consent import TOO_MANY_MESSAGE

DIALOG_LIMIT_SECONDS = 120.0
CALLER_MARGIN_SECONDS = 10.0
SHORTEST_CLIENT_LIMIT_SECONDS = 40.0
MAX_OPEN = 10
POLL_SECONDS = 0.05

Sleep = Callable[[float], Awaitable[None]]


class DialogResult(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    DENY_ALL = "deny_all"
    TIMED_OUT = "timed_out"
    DROPPED = "dropped"
    """The caller left, or ran out of time, before the person answered; never remembered."""
    UNAVAILABLE = "unavailable"


ANSWERS = {
    "allow": DialogResult.ALLOW,
    "deny": DialogResult.DENY,
    "deny_all": DialogResult.DENY_ALL,
}


class DialogRefused(Exception):
    """Nothing is asked: ``full`` (ten confirmations are open) or ``client_limit`` (the
    caller's tool-call limit is under 40 s)."""

    def __init__(self, reason: Literal["full", "client_limit"], message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def dialog_limit(client_limit: float) -> float:
    """How long a dialog stays open: 120 s, or 10 s less than the client's limit (NFR2)."""
    return min(DIALOG_LIMIT_SECONDS, client_limit - CALLER_MARGIN_SECONDS)


def client_limit_message(client_limit: float) -> str:
    return (
        f"The AI client gives one tool call {int(client_limit)} s, too little to confirm a "
        f"write in a dialog (at least {int(SHORTEST_CLIENT_LIMIT_SECONDS)} s are needed). Raise "
        "MCP_TOOL_TIMEOUT in the client's environment to at least 130000 (milliseconds) and "
        "restart it; nothing was sent."
    )


@dataclass(frozen=True)
class DialogRequest:
    """One write waiting for the person: what its dialog shows, when its call reached the
    broker, the caller's tool-call limit in seconds, and whether its caller is still there."""

    content: DialogContent
    arrived_at: datetime
    client_limit: float
    is_open: Callable[[], bool]

    @property
    def deadline(self) -> datetime:
        return self.arrived_at + timedelta(seconds=self.client_limit)


@dataclass(eq=False)
class _Item:
    request: DialogRequest
    result: asyncio.Future[DialogResult] = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )


class ConfirmationQueue:
    def __init__(
        self,
        dialog: ConfirmationDialog,
        *,
        clock: Callable[[], datetime],
        sleep: Sleep = asyncio.sleep,
        capacity: int = MAX_OPEN,
        poll: float = POLL_SECONDS,
    ) -> None:
        self._dialog = dialog
        self._clock = clock
        self._sleep = sleep
        self._capacity = capacity
        self._poll = poll
        self._items: list[_Item] = []
        self._serving: _Item | None = None
        self._runner: asyncio.Task[None] | None = None
        self._screen: OpenDialog | None = None
        self._shown_count: int | None = None
        self._closed = False

    @property
    def open_count(self) -> int:
        return len(self._items)

    @property
    def waiting(self) -> int:
        """How many writes wait behind the one whose dialog is (or is about to be) shown."""
        return max(0, len(self._items) - 1)

    async def ask(self, request: DialogRequest) -> DialogResult:
        """Queue one write and return what became of its dialog."""
        if self._closed:
            return DialogResult.DROPPED
        if request.client_limit < SHORTEST_CLIENT_LIMIT_SECONDS:
            raise DialogRefused("client_limit", client_limit_message(request.client_limit))
        if len(self._items) >= self._capacity:
            raise DialogRefused("full", TOO_MANY_MESSAGE)
        item = _Item(request)
        self._items.append(item)
        self._refresh_count()
        if self._runner is None or self._runner.done():
            self._runner = asyncio.get_running_loop().create_task(self._serve())
        try:
            return await asyncio.shield(item.result)
        except asyncio.CancelledError:
            self._settle(item, DialogResult.DROPPED)  # the caller went away: close its dialog
            if item is self._serving:
                self._close_screen()
            raise
        finally:
            if item is not self._serving:
                self._forget(item)

    def drop_all(self) -> None:
        """Logout: close the dialog on screen and drop every write, none of them sent."""
        for item in list(self._items):
            self._settle(item, DialogResult.DROPPED)
        self._close_screen()

    async def close(self) -> None:
        """Broker stop: drop everything, take the dialog off the screen, stop serving."""
        self._closed = True
        self.drop_all()
        runner, self._runner = self._runner, None
        if runner is not None:
            runner.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await runner
        self._close_screen()

    # Serving ------------------------------------------------------------------------------

    async def _serve(self) -> None:
        while self._items:
            item = self._items[0]
            self._serving = item
            try:
                if not item.result.done():
                    try:
                        result = await self._show(item)
                    except Exception:  # a broken dialog never lets a write through
                        result = DialogResult.UNAVAILABLE
                    self._settle(item, result)
            finally:
                self._serving = None
                self._forget(item)

    async def _show(self, item: _Item) -> DialogResult:
        request = item.request
        if self._out_of_time(request) or not request.is_open():
            return DialogResult.DROPPED
        try:
            screen = await self._dialog.open(request.content, self.waiting)
        except DialogUnavailable:
            return DialogResult.UNAVAILABLE
        self._screen, self._shown_count = screen, self.waiting
        shown_at = self._clock()
        left = (request.deadline - shown_at).total_seconds()
        limit = min(DIALOG_LIMIT_SECONDS, left - CALLER_MARGIN_SECONDS)
        try:
            while True:
                try:
                    answer = screen.answer()
                except DialogUnavailable:
                    return DialogResult.UNAVAILABLE
                if item.result.done() or not request.is_open():
                    return DialogResult.DROPPED
                if answer is not None:
                    return self._answered(answer)
                if limit <= 0 or (self._clock() - shown_at).total_seconds() >= limit:
                    return DialogResult.TIMED_OUT
                self._drop_waiting()
                self._refresh_count()
                await self._sleep(self._poll)
        finally:
            self._close_screen()

    def _answered(self, answer: DialogAnswer) -> DialogResult:
        result = ANSWERS[answer.choice]
        if result is DialogResult.DENY_ALL:
            # FR1.6.2: the writes the dialog counted when the button was pressed, oldest first.
            for waiting in self._items[1 : 1 + answer.waiting]:
                self._settle(waiting, DialogResult.DENY_ALL)
        return result

    def _drop_waiting(self) -> None:
        """FR1.6.4: drop each waiting write its caller can no longer receive."""
        for item in self._items[1:]:
            if not item.request.is_open() or self._out_of_time(item.request):
                self._settle(item, DialogResult.DROPPED)

    def _out_of_time(self, request: DialogRequest) -> bool:
        left = (request.deadline - self._clock()).total_seconds()
        return left <= CALLER_MARGIN_SECONDS

    def _settle(self, item: _Item, result: DialogResult) -> None:
        if not item.result.done():
            item.result.set_result(result)
        if item is not self._serving:
            self._forget(item)

    def _forget(self, item: _Item) -> None:
        with contextlib.suppress(ValueError):
            self._items.remove(item)
        self._refresh_count()

    def _refresh_count(self) -> None:
        if self._screen is None or self._shown_count is None:
            return
        count = self.waiting
        if count != self._shown_count:
            self._shown_count = count
            with contextlib.suppress(Exception):  # a failed update must not stop the queue
                self._screen.update(count)

    def _close_screen(self) -> None:
        screen, self._screen, self._shown_count = self._screen, None, None
        if screen is not None:
            with contextlib.suppress(Exception):
                screen.close()
