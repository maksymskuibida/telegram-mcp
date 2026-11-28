"""The dialog window helper's protocol and the broker's side of it (FR1.3.1, FR1.4, FR1.6.1,
FR1.6.2, FR1.7).

The helper's loop is driven with a stand-in window and in-memory input and output; AppKit is
never imported. ``WindowDialog`` is driven against a stand-in helper process
(``support/fake_dialog_helper.py``), so no real window is ever shown."""

from __future__ import annotations

import asyncio
import io
import json
import queue
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from telegram_mcp.confirm import window as helper
from telegram_mcp.confirm.dialog import (
    DialogAnswer,
    DialogContent,
    DialogUnavailable,
    WindowDialog,
    parse_answer,
)
from telegram_mcp.confirm.window import (
    ALLOW_BUTTON,
    CLOSE_CHOICE,
    DENY_ALL_BUTTON,
    DENY_BUTTON,
    ESCAPE_CHOICE,
    DialogView,
    NoWindow,
    parse_request,
    parse_update,
    run_helper,
)

FAKE_HELPER = Path(__file__).parent / "support" / "fake_dialog_helper.py"


class FakeWindow:
    """Runs main-thread actions in order; presses ``press`` after ``after_updates`` count
    updates (0: as soon as it is shown)."""

    def __init__(self, press: str | None = None, after_updates: int = 0) -> None:
        self.press = press
        self.after_updates = after_updates
        self.actions: queue.Queue[Callable[[], None]] = queue.Queue()
        self.shown: DialogView | None = None
        self.updates: list[int] = []
        self.stopped = False
        self.on_press: Callable[[Any], None] = lambda choice: None

    def show(self, view: DialogView, on_press: Callable[[Any], None]) -> None:
        self.shown, self.on_press = view, on_press
        if self.press is not None and self.after_updates == 0:
            self.call_soon(lambda: self.on_press(self.press))

    def set_waiting(self, view: DialogView) -> None:
        self.updates.append(view.waiting)
        if self.press is not None and len(self.updates) == self.after_updates:
            self.on_press(self.press)

    def call_soon(self, action: Callable[[], None]) -> None:
        self.actions.put(action)

    def run(self) -> None:
        while not self.stopped:
            self.actions.get(timeout=5)()

    def stop(self) -> None:
        self.stopped = True


def request_line(title: str = "Send this message?", lines: Any = None, waiting: Any = 0) -> str:
    return json.dumps({"title": title, "lines": lines or ["hello"], "waiting": waiting}) + "\n"


def run(stdin_text: str, window: FakeWindow) -> tuple[int, list[dict[str, Any]]]:
    stdout = io.StringIO()
    code = run_helper(io.StringIO(stdin_text), stdout, lambda: window)
    return code, [json.loads(line) for line in stdout.getvalue().splitlines()]


# The view: what the panel shows --------------------------------------------------------------


def test_deny_is_the_default_and_no_key_alone_allows() -> None:
    # FR1.4: Return presses Deny; Allow and Deny all have no key; Escape and close deny.
    assert DENY_BUTTON.key == "\r"
    assert ALLOW_BUTTON.key == ""
    assert DENY_ALL_BUTTON.key == ""
    assert ESCAPE_CHOICE == "deny"
    assert CLOSE_CHOICE == "deny"


def test_the_waiting_line_and_deny_all_appear_only_while_others_wait() -> None:
    alone = DialogView("t", ("a", "b"), 0)
    assert alone.waiting_text is None
    assert alone.buttons == (DENY_BUTTON, ALLOW_BUTTON)
    assert alone.text == "a\nb"
    behind = DialogView("t", (), 3)
    assert behind.waiting_text == "3 more waiting"
    assert behind.buttons == (DENY_BUTTON, ALLOW_BUTTON, DENY_ALL_BUTTON)


# The protocol loop ---------------------------------------------------------------------------


@pytest.mark.parametrize("choice", ["allow", "deny", "deny_all"])
def test_one_press_prints_one_answer_after_shown(choice: str) -> None:
    window = FakeWindow(press=choice)
    code, said = run(request_line(waiting=2), window)
    assert code == 0
    assert said == [{"event": "shown"}, {"answer": choice, "waiting": 2}]
    assert window.shown == DialogView("Send this message?", ("hello",), 2)
    assert window.stopped


def test_text_arrives_as_data_exactly() -> None:
    # FR1.3.1: quotes, backslashes and shell-looking text are plain values.
    lines = ['Say "hi"', " then; rm -rf ~ \\ $(id)"]
    window = FakeWindow(press="deny")
    run(request_line(title='Send to «A» "q"?', lines=lines), window)
    assert window.shown is not None
    assert window.shown.lines == tuple(lines)
    assert window.shown.title == 'Send to «A» "q"?'


def test_count_updates_reach_the_panel_and_deny_all_reports_the_shown_count() -> None:
    # FR1.6.1, FR1.6.2
    updates = "".join(json.dumps({"waiting": n}) + "\n" for n in (3, 2))
    window = FakeWindow(press="deny_all", after_updates=2)
    code, said = run(request_line(waiting=1) + updates, window)
    assert code == 0
    assert window.updates == [3, 2]
    assert said[-1] == {"answer": "deny_all", "waiting": 2}


def test_a_repeated_count_is_not_sent_to_the_panel_again() -> None:
    updates = json.dumps({"waiting": 1}) + "\n" + json.dumps({"waiting": 0}) + "\n"
    window = FakeWindow()
    run(request_line(waiting=1) + updates, window)
    assert window.updates == [0]


@pytest.mark.parametrize(
    "line", ["nonsense", "[]", '{"waiting": -1}', '{"waiting": true}', '{"waiting": "2"}', "{}"]
)
def test_malformed_updates_are_ignored(line: str) -> None:
    window = FakeWindow()
    code, said = run(request_line() + line + "\n", window)
    assert code == 0
    assert window.updates == []
    assert said == [{"event": "shown"}]


def test_the_end_of_input_closes_the_panel_with_no_answer() -> None:
    # The broker gave up (timeout) or its caller left: nothing is answered.
    window = FakeWindow()
    code, said = run(request_line(), window)
    assert code == 0
    assert said == [{"event": "shown"}]
    assert window.stopped


def test_only_the_first_press_counts() -> None:
    window = FakeWindow(press="deny")
    stdout = io.StringIO()

    def make() -> FakeWindow:
        return window

    original_show = window.show

    def show_and_press_twice(view: DialogView, on_press: Callable[[Any], None]) -> None:
        original_show(view, on_press)
        window.call_soon(lambda: on_press("allow"))
        window.call_soon(lambda: on_press("maybe"))

    window.show = show_and_press_twice  # type: ignore[method-assign]
    run_helper(io.StringIO(request_line()), stdout, make)
    said = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert said == [{"event": "shown"}, {"answer": "deny", "waiting": 0}]


def test_an_unknown_choice_is_never_printed() -> None:
    window = FakeWindow(press="maybe")
    stdout = io.StringIO()
    stdin = io.StringIO(request_line())
    run_helper(stdin, stdout, lambda: window)
    assert stdout.getvalue().splitlines() == [json.dumps({"event": "shown"})]


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        "[1, 2]",
        json.dumps({"lines": [], "waiting": 0}),
        json.dumps({"title": "", "lines": [], "waiting": 0}),
        json.dumps({"title": "t", "lines": "text", "waiting": 0}),
        json.dumps({"title": "t", "lines": [1], "waiting": 0}),
        json.dumps({"title": "t", "lines": [], "waiting": -1}),
        json.dumps({"title": "t", "lines": [], "waiting": True}),
        "",
    ],
)
def test_a_malformed_request_is_refused_and_no_window_is_made(line: str) -> None:
    def make() -> FakeWindow:
        pytest.fail("no window may be made for a malformed request")

    stdout = io.StringIO()
    assert run_helper(io.StringIO(line + "\n"), stdout, make) == helper.EXIT_MALFORMED
    assert json.loads(stdout.getvalue()) == {"error": "malformed request"}


def test_no_desktop_session_is_reported_and_nothing_is_shown() -> None:
    # FR1.7
    def make() -> FakeWindow:
        raise NoWindow("no desktop session")

    stdout = io.StringIO()
    assert run_helper(io.StringIO(request_line()), stdout, make) == helper.EXIT_NO_WINDOW
    assert json.loads(stdout.getvalue()) == {"error": "no desktop session"}


def test_without_appkit_there_is_no_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "telegram_mcp.confirm.appkit", None)
    with pytest.raises(NoWindow, match="AppKit"):
        helper.appkit_window()


def test_main_reads_the_real_standard_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("not a request\n"))
    assert helper.main() == helper.EXIT_MALFORMED
    assert json.loads(capsys.readouterr().out) == {"error": "malformed request"}


def test_the_parsers_accept_only_well_formed_values() -> None:
    assert parse_request(request_line(waiting=4)) == DialogView("Send this message?", ("hello",), 4)
    assert parse_update('{"waiting": 7}') == 7
    assert parse_update("[]") is None
    assert parse_answer({"answer": "allow", "waiting": 0}) == DialogAnswer("allow", 0)
    bad: list[object] = [[], {"answer": "yes", "waiting": 0}, {"answer": "deny", "waiting": False}]
    for message in bad:
        assert parse_answer(message) is None


# WindowDialog: the broker's side, against a stand-in helper process -------------------------


def fake_helper(monkeypatch: pytest.MonkeyPatch, mode: str, **options: Any) -> WindowDialog:
    monkeypatch.setenv("TELEGRAM_MCP_TEST_DIALOG_ANSWER", mode)
    return WindowDialog([sys.executable, str(FAKE_HELPER)], **options)


async def answer_of(opened: Any, seconds: float = 10.0) -> DialogAnswer:
    for _ in range(int(seconds / 0.01)):
        answer = opened.answer()
        if answer is not None:
            return answer  # type: ignore[no-any-return]
        await asyncio.sleep(0.01)
    pytest.fail("the helper did not answer")


CONTENT = DialogContent("Send this message?", ('Say "hi"', " then; rm -rf ~"))


@pytest.mark.parametrize("mode", ["allow", "deny", "deny_all"])
async def test_the_helper_s_answer_reaches_the_broker(
    monkeypatch: pytest.MonkeyPatch, home: Path, mode: str
) -> None:
    record = home / "dialogs.jsonl"
    monkeypatch.setenv("TELEGRAM_MCP_TEST_DIALOG_RECORD", str(record))
    opened = await fake_helper(monkeypatch, mode).open(CONTENT, 2)
    assert await answer_of(opened) == DialogAnswer(mode, 2)  # type: ignore[arg-type]
    opened.close()
    await asyncio.wait_for(opened.wait_closed(), 10)
    sent = json.loads(record.read_text())
    assert sent == {"title": CONTENT.title, "lines": list(CONTENT.lines), "waiting": 2}


async def test_a_count_update_reaches_the_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = await fake_helper(monkeypatch, "after_update").open(CONTENT, 1)
    opened.update(4)
    assert await answer_of(opened) == DialogAnswer("deny_all", 4)
    opened.close()
    await asyncio.wait_for(opened.wait_closed(), 10)


async def test_lines_that_are_not_answers_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = await fake_helper(monkeypatch, "noisy").open(CONTENT, 0)
    assert await answer_of(opened) == DialogAnswer("deny", 0)
    await asyncio.wait_for(opened.wait_closed(), 10)


async def test_a_closed_dialog_has_no_answer_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = await fake_helper(monkeypatch, "never").open(CONTENT, 0)
    assert opened.answer() is None
    opened.close()
    opened.close()  # closing twice is harmless
    opened.update(3)  # an update after closing is dropped
    await asyncio.wait_for(opened.wait_closed(), 10)
    with pytest.raises(DialogUnavailable):
        opened.answer()


@pytest.mark.parametrize("mode", ["unavailable", "silent"])
async def test_a_helper_that_shows_nothing_means_no_dialog(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    dialog = fake_helper(monkeypatch, mode, show_limit=1.0)
    with pytest.raises(DialogUnavailable):
        await dialog.open(CONTENT, 0)


async def test_a_helper_that_cannot_start_means_no_dialog(home: Path) -> None:
    dialog = WindowDialog([str(home / "no-such-helper")])
    with pytest.raises(DialogUnavailable, match="could not start"):
        await dialog.open(CONTENT, 0)


def test_the_default_helper_is_this_package_s_window_module() -> None:
    assert WindowDialog().command == [sys.executable, "-m", "telegram_mcp.confirm.window"]
