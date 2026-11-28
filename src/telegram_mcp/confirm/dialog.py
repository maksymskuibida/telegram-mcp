"""The boundary between the broker and the person: one dialog per write (FR1.3, FR1.4, FR1.7).

``ConfirmationDialog`` opens a dialog and hands back an ``OpenDialog`` the queue watches: it
answers with the button the person pressed and the waiting count the dialog showed then, takes
new waiting counts while it is open, and is closed when the queue is done with it.

``WindowDialog`` is the real one. It starts the helper process ``python -m
telegram_mcp.confirm.window`` for each dialog and speaks JSON lines with it: the request (title,
lines, waiting count) and later count updates go in on its standard input, and the helper
answers ``{"event": "shown"}`` once the window is on screen, then one ``{"answer": ...,
"waiting": n}``. Text from Telegram or Claude only ever travels as JSON string values, never as
part of a script or a command line (FR1.3.1). A helper that does not say it is on screen within
five seconds, fails to start, or ends without an answer means no dialog can be shown, and the
write is refused (FR1.7)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

HELPER_MODULE = "telegram_mcp.confirm.window"
SHOW_LIMIT_SECONDS = 5.0
LINE_LIMIT = 2**20

Choice = Literal["allow", "deny", "deny_all"]
CHOICES: tuple[Choice, ...] = ("allow", "deny", "deny_all")


class DialogUnavailable(Exception):
    """No dialog can be shown, or the one shown went away without an answer."""


@dataclass(frozen=True)
class DialogContent:
    """What one dialog shows: a title line and the lines under it, as plain text."""

    title: str
    lines: tuple[str, ...] = ()


@dataclass(frozen=True)
class DialogAnswer:
    """The button pressed, and how many waiting writes the dialog showed at that moment."""

    choice: Choice
    waiting: int


class OpenDialog(Protocol):
    def answer(self) -> DialogAnswer | None:
        """The person's answer, or None while the dialog is still open. Raises
        :class:`DialogUnavailable` when the dialog went away without one."""
        ...

    def update(self, waiting: int) -> None:
        """Show a new waiting count."""
        ...

    def close(self) -> None:
        """Take the dialog off the screen; any later answer is ignored."""
        ...


class ConfirmationDialog(Protocol):
    async def open(self, content: DialogContent, waiting: int) -> OpenDialog:
        """Show a dialog, or raise :class:`DialogUnavailable`."""
        ...


def parse_answer(message: Any) -> DialogAnswer | None:
    """The answer in one helper message, or None when the message is not a valid answer."""
    if not isinstance(message, dict):
        return None
    choice, waiting = message.get("answer"), message.get("waiting")
    if choice not in CHOICES:
        return None
    if not isinstance(waiting, int) or isinstance(waiting, bool) or waiting < 0:
        return None
    return DialogAnswer(choice=choice, waiting=waiting)


class _Window:
    """One running helper process and what it has said so far."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self._process = process
        self._shown = asyncio.Event()
        self._ended = asyncio.Event()
        self._answer: DialogAnswer | None = None
        self._closed = False
        self._reader = asyncio.get_running_loop().create_task(self._read())

    def send(self, message: dict[str, Any]) -> None:
        stdin = self._process.stdin
        if stdin is None or self._closed:
            return
        with contextlib.suppress(ConnectionError, RuntimeError):
            stdin.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")

    async def wait_shown(self) -> None:
        shown = asyncio.ensure_future(self._shown.wait())
        ended = asyncio.ensure_future(self._ended.wait())
        try:
            await asyncio.wait({shown, ended}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            shown.cancel()
            ended.cancel()
        if not self._shown.is_set():
            raise DialogUnavailable("the dialog helper ended before showing a window")

    async def _read(self) -> None:
        stdout = self._process.stdout
        try:
            while stdout is not None:
                line = await stdout.readline()
                if not line:
                    break
                self._take(line)
                if self._answer is not None:
                    break
        except (ValueError, ConnectionError):
            pass
        finally:
            with contextlib.suppress(ProcessLookupError):
                if self._answer is None:
                    self._process.kill()
            await self._process.wait()
            self._ended.set()

    def _take(self, line: bytes) -> None:
        try:
            message = json.loads(line)
        except ValueError:
            return
        if isinstance(message, dict) and message.get("event") == "shown":
            self._shown.set()
            return
        answer = parse_answer(message)
        if answer is not None and self._shown.is_set():
            self._answer = answer

    def answer(self) -> DialogAnswer | None:
        if self._answer is not None:
            return self._answer
        if self._ended.is_set():
            raise DialogUnavailable("the dialog closed without an answer")
        return None

    def update(self, waiting: int) -> None:
        self.send({"waiting": waiting})

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._process.stdin is not None:
            self._process.stdin.close()
        with contextlib.suppress(ProcessLookupError):
            if self._process.returncode is None:
                self._process.kill()

    async def wait_closed(self) -> None:
        """Wait until the helper process has ended and been reaped."""
        await self._ended.wait()


class WindowDialog:
    """Each dialog is a helper process showing a native window (see the module text)."""

    def __init__(
        self, command: Sequence[str] | None = None, *, show_limit: float = SHOW_LIMIT_SECONDS
    ) -> None:
        self.command = list(command) if command else [sys.executable, "-m", HELPER_MODULE]
        self.show_limit = show_limit

    async def open(self, content: DialogContent, waiting: int) -> _Window:
        try:
            process = await asyncio.create_subprocess_exec(
                *self.command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=LINE_LIMIT,
            )
        except OSError as error:
            raise DialogUnavailable(f"the dialog helper could not start: {error}") from error
        window = _Window(process)
        window.send({"title": content.title, "lines": list(content.lines), "waiting": waiting})
        try:
            await asyncio.wait_for(window.wait_shown(), self.show_limit)
        except (TimeoutError, DialogUnavailable) as error:
            window.close()
            raise DialogUnavailable("no dialog could be shown on this Mac's screen") from error
        return window
