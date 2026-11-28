"""The dialog window helper: ``python -m telegram_mcp.confirm.window`` (FR1.3, FR1.4, FR1.6.1,
FR1.6.2).

The broker starts one helper per dialog. The helper reads one JSON request from standard input
(``title``, ``lines``, ``waiting``), shows a native macOS panel in front of every other window,
and prints ``{"event": "shown"}``. While it is open, each further input line ``{"waiting": n}``
changes the "N more waiting" line. When the person presses a button it prints one line,
``{"answer": "allow" | "deny" | "deny_all", "waiting": n}`` with the count it showed, and
exits. When its input ends (the broker gave up or went away) it closes with no answer.

Deny is the default button: Return presses it. Escape and the window's close button answer
Deny too. Allow has no key at all, so no key alone ever allows (FR1.4). Deny all is shown only
while other writes wait. Every text arrives as a JSON string and is put on screen as a plain
label value, never read as markup or a script (FR1.3.1).

The protocol loop (:func:`run_helper`) is separate from the AppKit adapter so the tests drive
it with a stand-in window and never import AppKit."""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, Protocol, TextIO, TypeGuard

from telegram_mcp.confirm.dialog import CHOICES, Choice

APP_TITLE = "Telegram: confirm an action Claude asked for"
EXIT_MALFORMED = 2
EXIT_NO_WINDOW = 3


@dataclass(frozen=True)
class Button:
    label: str
    choice: Choice
    key: str
    """The key equivalent: Return for Deny, none for the others."""


ALLOW_BUTTON = Button("Allow", "allow", "")
DENY_BUTTON = Button("Deny", "deny", "\r")
DENY_ALL_BUTTON = Button("Deny all", "deny_all", "")
ESCAPE_CHOICE: Choice = "deny"
"""What Escape answers (FR1.4)."""
CLOSE_CHOICE: Choice = "deny"
"""What the window's close button answers (FR1.4)."""


@dataclass(frozen=True)
class DialogView:
    """What the panel shows, independent of AppKit."""

    title: str
    lines: tuple[str, ...]
    waiting: int

    @property
    def waiting_text(self) -> str | None:
        """FR1.6.1: "3 more waiting", or nothing when no other write waits."""
        return f"{self.waiting} more waiting" if self.waiting > 0 else None

    @property
    def buttons(self) -> tuple[Button, ...]:
        """Right to left as macOS lays them out: Deny (the default), Allow, then Deny all
        only while other writes wait (FR1.6.2)."""
        if self.waiting > 0:
            return (DENY_BUTTON, ALLOW_BUTTON, DENY_ALL_BUTTON)
        return (DENY_BUTTON, ALLOW_BUTTON)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


class Window(Protocol):
    def show(self, view: DialogView, on_press: Callable[[Choice], None]) -> None:
        """Put the panel on screen, in front, with ``view``; runs on the main thread."""
        ...

    def set_waiting(self, view: DialogView) -> None:
        """Show ``view``'s new waiting count; runs on the main thread."""
        ...

    def call_soon(self, action: Callable[[], None]) -> None:
        """Run ``action`` on the main thread; safe to call from any thread."""
        ...

    def run(self) -> None:
        """Run the main loop until :meth:`stop`."""
        ...

    def stop(self) -> None: ...


class NoWindow(Exception):
    """No window can be shown here (no desktop session, or AppKit is missing)."""


def parse_request(line: str) -> DialogView | None:
    """The first input line as a view, or None when it is not a valid request."""
    try:
        message = json.loads(line)
    except ValueError:
        return None
    if not isinstance(message, dict):
        return None
    title, lines, waiting = message.get("title"), message.get("lines"), message.get("waiting")
    if not isinstance(title, str) or not title:
        return None
    if not isinstance(lines, list) or not all(isinstance(item, str) for item in lines):
        return None
    if not _is_count(waiting):
        return None
    return DialogView(title=title, lines=tuple(lines), waiting=waiting)


def parse_update(line: str) -> int | None:
    """The waiting count of an update line, or None when the line is not one."""
    try:
        message = json.loads(line)
    except ValueError:
        return None
    if not isinstance(message, dict):
        return None
    waiting = message.get("waiting")
    return waiting if _is_count(waiting) else None


def _is_count(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


class _Session:
    """The open panel's state, touched only on the main thread."""

    def __init__(self, view: DialogView, stdout: TextIO, window: Window) -> None:
        self.view = view
        self.stdout = stdout
        self.window = window
        self.answered = False

    def press(self, choice: Choice) -> None:
        if self.answered or choice not in CHOICES:
            return
        self.answered = True
        _say(self.stdout, {"answer": choice, "waiting": self.view.waiting})
        self.window.stop()

    def set_waiting(self, waiting: int) -> None:
        if self.answered or waiting == self.view.waiting:
            return
        self.view = replace(self.view, waiting=waiting)
        self.window.set_waiting(self.view)

    def end(self) -> None:
        """The broker closed its side: leave with no answer."""
        if not self.answered:
            self.answered = True
            self.window.stop()


def _read_updates(stdin: TextIO, session: _Session) -> None:
    """In a background thread: hand each count update to the main thread; at the end of input,
    close the panel there."""
    window = session.window
    for line in stdin:
        waiting = parse_update(line)
        if waiting is not None:
            window.call_soon(partial(session.set_waiting, waiting))
    window.call_soon(session.end)


def _say(stdout: TextIO, message: dict[str, Any]) -> None:
    stdout.write(json.dumps(message) + "\n")
    stdout.flush()


def run_helper(stdin: TextIO, stdout: TextIO, make_window: Callable[[], Window]) -> int:
    """Read the request, show the panel, relay updates, print the one answer."""
    view = parse_request(stdin.readline())
    if view is None:
        _say(stdout, {"error": "malformed request"})
        return EXIT_MALFORMED
    try:
        window = make_window()
    except NoWindow as error:
        _say(stdout, {"error": str(error)})
        return EXIT_NO_WINDOW
    session = _Session(view, stdout, window)
    window.show(view, session.press)
    _say(stdout, {"event": "shown"})
    reader = threading.Thread(target=_read_updates, args=(stdin, session), daemon=True)
    reader.start()
    window.run()
    return 0


def appkit_window() -> Window:
    """The real panel. AppKit is imported here only, in the helper process."""
    try:
        from telegram_mcp.confirm.appkit import AppKitWindow
    except ImportError as error:
        raise NoWindow(f"AppKit is not available: {error}") from error
    return AppKitWindow()


def main() -> int:
    return run_helper(sys.stdin, sys.stdout, appkit_window)


if __name__ == "__main__":
    sys.exit(main())
