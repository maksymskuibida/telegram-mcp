"""A stand-in for the broker's confirmation dialog. No test ever shows a real window.

``FakeDialog`` implements the ``ConfirmationDialog`` boundary: it records every dialog it is
asked to open and every waiting count sent to it, and answers from a script. Each script entry
is one of:

- ``allow``, ``deny``, ``deny_all``: answered as soon as the broker first looks;
- ``never``: open until the broker gives up or closes it;
- ``manual``: open until the test calls ``respond`` on it;
- ``unavailable``: the dialog cannot be shown (no desktop session);
- ``fail``: shown, then gone without an answer (the helper crashed).

With the script used up, every further dialog answers ``default`` (``deny`` unless a test
says otherwise), so a test that forgot to script a dialog never sends anything."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

from telegram_mcp.confirm.dialog import DialogAnswer, DialogContent, DialogUnavailable

ANSWERED = ("allow", "deny", "deny_all")


@dataclass(eq=False)
class FakeOpenDialog:
    content: DialogContent
    counts: list[int]
    """The waiting count it was opened with, then every update, in order."""
    mode: str
    closed: bool = False
    _answer: DialogAnswer | None = None
    _failed: bool = False

    @property
    def title(self) -> str:
        return self.content.title

    @property
    def text(self) -> str:
        return "\n".join([self.content.title, *self.content.lines])

    @property
    def waiting(self) -> int:
        return self.counts[-1]

    def respond(self, choice: str, waiting: int | None = None) -> None:
        """The person presses a button; Deny all covers the count the dialog shows."""
        shown = self.waiting if waiting is None else waiting
        self._answer = DialogAnswer(choice=choice, waiting=shown)  # type: ignore[arg-type]

    def fail(self) -> None:
        self._failed = True

    def answer(self) -> DialogAnswer | None:
        if self._failed:
            raise DialogUnavailable("the dialog went away without an answer")
        if self._answer is None and self.mode in ANSWERED:
            self.respond(self.mode)
        return self._answer

    def update(self, waiting: int) -> None:
        self.counts.append(waiting)

    def close(self) -> None:
        self.closed = True


class FakeDialog:
    def __init__(self, script: Iterable[str] = (), *, default: str = "deny") -> None:
        self.script: deque[str] = deque(script)
        self.default = default
        self.opened: list[FakeOpenDialog] = []
        self.refused = 0

    def then(self, *entries: str) -> FakeDialog:
        self.script.extend(entries)
        return self

    async def open(self, content: DialogContent, waiting: int) -> FakeOpenDialog:
        mode = self.script.popleft() if self.script else self.default
        await asyncio.sleep(0)
        if mode == "unavailable":
            self.refused += 1
            raise DialogUnavailable("no desktop session")
        dialog = FakeOpenDialog(content=content, counts=[waiting], mode=mode)
        if mode == "fail":
            dialog.fail()
        self.opened.append(dialog)
        return dialog

    @property
    def last(self) -> FakeOpenDialog:
        assert self.opened, "no dialog was shown"
        return self.opened[-1]

    @property
    def on_screen(self) -> list[FakeOpenDialog]:
        return [dialog for dialog in self.opened if not dialog.closed]
