"""The AppKit panel the dialog helper shows (FR1.3.1, FR1.4, FR1.6.1, FR1.6.2, FR1.7).

``confirm/appkit.py`` is loaded with stand-ins for every module it imports (``objc``,
``AppKit``, ``Foundation``, ``PyObjCTools``), so real AppKit is never imported and no window is
ever made. The stand-ins record what the adapter builds the panel with: each button's title and
key, which button is the default, what is hidden, and the exact text put on screen."""

from __future__ import annotations

import importlib
import io
import json
import queue
import sys
import types
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, ClassVar, Self

import pytest

from telegram_mcp.confirm import window as helper
from telegram_mcp.confirm.window import APP_TITLE, DialogView, NoWindow, run_helper

ADAPTER = "telegram_mcp.confirm.appkit"

TITLED, CLOSABLE = 1, 2
FLOATING_LEVEL = 3
ACCESSORY_POLICY = 1


class FakeObject:
    """Any AppKit or Foundation object: each ``setX_(value)`` call is kept as ``props["x"]``."""

    def __init__(self) -> None:
        self.props: dict[str, Any] = {}
        self.subviews: list[FakeObject] = []

    @classmethod
    def alloc(cls) -> Self:
        return cls()

    def init(self) -> Self:
        return self

    def initWithFrame_(self, frame: Any) -> Self:
        self.props["frame"] = frame
        return self

    def addSubview_(self, view: FakeObject) -> None:
        self.subviews.append(view)

    def __getattr__(self, name: str) -> Callable[..., Any]:
        # Only setters are made up; a method the adapter subclass defines (or one nothing
        # here stands in for) is looked up normally and fails loudly when missing.
        if name.startswith("set") and name.endswith("_") and len(name) > 4:
            key = name[3].lower() + name[4:-1]

            def record(value: Any) -> None:
                self.props[key] = value

            return record
        raise AttributeError(name)


class FakePanel(FakeObject):
    made: ClassVar[list[FakePanel]] = []
    """Every panel built, in order; the fixture starts each test with an empty list."""

    def __init__(self) -> None:
        super().__init__()
        self.content = FakeObject()
        self.front = False
        self.ordered_out = False
        FakePanel.made.append(self)

    def initWithContentRect_styleMask_backing_defer_(
        self, rect: Any, mask: int, backing: Any, defer: bool
    ) -> Self:
        self.props.update(frame=rect, styleMask=mask, backing=backing, defer=defer)
        return self

    def contentView(self) -> FakeObject:
        return self.content

    def center(self) -> None:
        self.props["centered"] = True

    def makeKeyAndOrderFront_(self, sender: Any) -> None:
        self.front = True

    def makeFirstResponder_(self, view: Any) -> None:
        self.props["firstResponder"] = view

    def orderOut_(self, sender: Any) -> None:
        self.ordered_out = True


class FakeButton(FakeObject):
    def __init__(self) -> None:
        super().__init__()
        self._cell = object()

    def tag(self) -> int:
        return int(self.props["tag"])

    def cell(self) -> object:
        return self._cell


class FakeTextField(FakeObject):
    @classmethod
    def labelWithString_(cls, text: str) -> FakeTextField:
        label = cls()
        label.props.update(stringValue=text, wraps=False)
        return label

    @classmethod
    def wrappingLabelWithString_(cls, text: str) -> FakeTextField:
        label = cls()
        label.props.update(stringValue=text, wraps=True)
        return label


class FakeScrollView(FakeObject):
    pass


class FakeTextView(FakeObject):
    pass


class FakeFont:
    @staticmethod
    def boldSystemFontOfSize_(size: float) -> tuple[str, float]:
        return ("bold", size)

    @staticmethod
    def systemFontOfSize_(size: float) -> tuple[str, float]:
        return ("system", size)


class FakeApp(FakeObject):
    def __init__(self) -> None:
        super().__init__()
        self.activated: bool | None = None

    def activateIgnoringOtherApps_(self, flag: bool) -> None:
        self.activated = flag


@dataclass
class FakeAppHelper:
    """``PyObjCTools.AppHelper``: a main loop that runs ``callAfter`` actions in order."""

    actions: queue.Queue[Callable[[], None]] = field(default_factory=queue.Queue)
    loop_options: dict[str, Any] | None = None
    stopped: bool = False

    def callAfter(self, action: Callable[[], None]) -> None:
        self.actions.put(action)

    def runEventLoop(self, **options: Any) -> None:
        self.loop_options = options
        while not self.stopped:
            self.actions.get(timeout=5)()

    def stopEventLoop(self) -> None:
        self.stopped = True


@dataclass
class Kit:
    adapter: types.ModuleType
    app: FakeApp
    screens: list[object]
    app_helper: FakeAppHelper

    def window(self) -> Any:
        return self.adapter.AppKitWindow()


def identity_selector(signature: bytes) -> Callable[[Any], Any]:
    assert signature == b"Z@:@"  # windowShouldClose: answers a BOOL
    return lambda method: method


def module(name: str, **members: Any) -> types.ModuleType:
    made = types.ModuleType(name)
    for key, value in members.items():
        setattr(made, key, value)
    return made


@pytest.fixture
def kit(monkeypatch: pytest.MonkeyPatch) -> Iterator[Kit]:
    FakePanel.made = []
    app = FakeApp()
    screens: list[object] = [object()]
    app_helper = FakeAppHelper()
    appkit = module(
        "AppKit",
        NSApplication=types.SimpleNamespace(sharedApplication=lambda: app),
        NSApplicationActivationPolicyAccessory=ACCESSORY_POLICY,
        NSBackingStoreBuffered=2,
        NSBezelStyleRounded=1,
        NSButton=FakeButton,
        NSFloatingWindowLevel=FLOATING_LEVEL,
        NSFont=FakeFont,
        NSMakeRect=lambda x, y, width, height: (x, y, width, height),
        NSPanel=FakePanel,
        NSScreen=types.SimpleNamespace(screens=lambda: list(screens)),
        NSScrollView=FakeScrollView,
        NSTextField=FakeTextField,
        NSTextView=FakeTextView,
        NSWindowStyleMaskClosable=CLOSABLE,
        NSWindowStyleMaskTitled=TITLED,
    )
    fakes = {
        "objc": module("objc", typedSelector=identity_selector),
        "AppKit": appkit,
        "Foundation": module("Foundation", NSObject=FakeObject),
        "PyObjCTools": module("PyObjCTools", AppHelper=app_helper),
        "PyObjCTools.AppHelper": app_helper,
    }
    for name, fake in fakes.items():
        monkeypatch.setitem(sys.modules, name, fake)
    monkeypatch.delitem(sys.modules, ADAPTER, raising=False)
    adapter = importlib.import_module(ADAPTER)
    try:
        yield Kit(adapter, app, screens, app_helper)
    finally:
        # The adapter built on the stand-ins must not outlive this test.
        sys.modules.pop(ADAPTER, None)
        package = sys.modules["telegram_mcp.confirm"]
        if getattr(package, "appkit", None) is adapter:
            delattr(package, "appkit")


class Shown:
    """What one panel was built with, read from the stand-ins."""

    def __init__(self, panel: FakePanel) -> None:
        self.panel = panel
        views = panel.content.subviews
        self.buttons = {view.props["title"]: view for view in views if isinstance(view, FakeButton)}
        labels = [view for view in views if isinstance(view, FakeTextField)]
        self.title = next(label for label in labels if label.props["wraps"])
        self.waiting = next(label for label in labels if not label.props["wraps"])
        self.scrolls = [view for view in views if isinstance(view, FakeScrollView)]

    @property
    def target(self) -> Any:
        return self.panel.props["delegate"]

    @property
    def body(self) -> FakeObject:
        (scroll,) = self.scrolls
        document: FakeObject = scroll.props["documentView"]
        return document


def show(kit: Kit, view: DialogView) -> tuple[Any, Shown, list[str]]:
    pressed: list[str] = []
    window = kit.window()
    window.show(view, pressed.append)
    return window, Shown(FakePanel.made[-1]), pressed


# The panel and its place on screen ------------------------------------------------------------


def test_the_panel_floats_in_front_and_the_helper_is_activated(kit: Kit) -> None:
    # NFR3: the dialog appears in front of whatever the person is doing.
    _, shown, _ = show(kit, DialogView("Send this message?", ("hello",), 0))
    panel = shown.panel
    assert kit.adapter.NSPanel is FakePanel  # the stand-in, never the real AppKit
    assert kit.app.props["activationPolicy"] == ACCESSORY_POLICY
    assert panel.props["title"] == APP_TITLE
    assert panel.props["styleMask"] == TITLED | CLOSABLE
    assert panel.props["level"] == FLOATING_LEVEL
    assert panel.props["hidesOnDeactivate"] is False
    assert panel.props["centered"] is True
    assert kit.app.activated is True
    assert panel.front
    assert panel.canBecomeKeyWindow() is True


def test_no_screen_means_no_window(kit: Kit) -> None:
    # FR1.7: with no desktop session there is nothing to show the dialog on.
    kit.screens.clear()
    with pytest.raises(NoWindow, match="no desktop session"):
        kit.window()
    assert FakePanel.made == []


def test_the_helper_makes_the_real_adapter_s_window(kit: Kit) -> None:
    assert isinstance(helper.appkit_window(), kit.adapter.AppKitWindow)


# Buttons and keys (FR1.4) ---------------------------------------------------------------------


def test_deny_has_the_return_key_and_is_the_default(kit: Kit) -> None:
    _, shown, _ = show(kit, DialogView("Send?", ("hello",), 0))
    deny = shown.buttons["Deny"]
    assert deny.props["keyEquivalent"] == "\r"
    assert shown.panel.props["defaultButtonCell"] is deny.cell()
    assert shown.panel.props["firstResponder"] is deny


def test_allow_and_deny_all_have_no_key(kit: Kit) -> None:
    _, shown, _ = show(kit, DialogView("Send?", ("hello",), 2))
    assert shown.buttons["Allow"].props["keyEquivalent"] == ""
    assert shown.buttons["Deny all"].props["keyEquivalent"] == ""
    assert set(shown.buttons) == {"Deny", "Allow", "Deny all"}


@pytest.mark.parametrize(
    ("label", "choice"), [("Deny", "deny"), ("Allow", "allow"), ("Deny all", "deny_all")]
)
def test_each_button_answers_its_own_choice(kit: Kit, label: str, choice: str) -> None:
    _, shown, pressed = show(kit, DialogView("Send?", ("hello",), 1))
    button = shown.buttons[label]
    assert button.props["action"] == "pressed:"
    assert button.props["target"] is shown.target
    shown.target.pressed_(button)
    assert pressed == [choice]


def test_a_button_with_an_unknown_tag_answers_deny(kit: Kit) -> None:
    _, shown, pressed = show(kit, DialogView("Send?", ("hello",), 0))
    stray = FakeButton()
    stray.setTag_(99)
    shown.target.pressed_(stray)
    assert pressed == ["deny"]


def test_escape_answers_deny(kit: Kit) -> None:
    _, shown, pressed = show(kit, DialogView("Send?", ("hello",), 0))
    shown.panel.cancelOperation_(None)
    assert pressed == ["deny"]


def test_the_close_button_answers_deny_and_leaves_closing_to_the_helper(kit: Kit) -> None:
    _, shown, pressed = show(kit, DialogView("Send?", ("hello",), 0))
    assert shown.target.windowShouldClose_(shown.panel) is False
    assert pressed == ["deny"]


# The waiting count and Deny all (FR1.6.1, FR1.6.2) -------------------------------------------


def test_deny_all_and_the_waiting_line_are_hidden_when_nothing_waits(kit: Kit) -> None:
    _, shown, _ = show(kit, DialogView("Send?", ("hello",), 0))
    assert shown.buttons["Deny all"].props["hidden"] is True
    assert shown.waiting.props["hidden"] is True
    assert shown.waiting.props["stringValue"] == ""


def test_deny_all_and_the_waiting_line_show_when_writes_wait(kit: Kit) -> None:
    _, shown, _ = show(kit, DialogView("Send?", ("hello",), 2))
    assert shown.buttons["Deny all"].props["hidden"] is False
    assert shown.waiting.props["hidden"] is False
    assert shown.waiting.props["stringValue"] == "2 more waiting"


def test_a_count_update_changes_the_waiting_line_and_deny_all(kit: Kit) -> None:
    window, shown, _ = show(kit, DialogView("Send?", ("hello",), 0))
    window.set_waiting(DialogView("Send?", ("hello",), 3))
    assert shown.waiting.props["stringValue"] == "3 more waiting"
    assert shown.waiting.props["hidden"] is False
    assert shown.buttons["Deny all"].props["hidden"] is False
    window.set_waiting(DialogView("Send?", ("hello",), 0))
    assert shown.waiting.props["stringValue"] == ""
    assert shown.waiting.props["hidden"] is True
    assert shown.buttons["Deny all"].props["hidden"] is True


# The text, as data (FR1.3.1) ------------------------------------------------------------------


def test_the_title_and_text_are_set_verbatim(kit: Kit) -> None:
    lines = ('Say "hi" to «A»', "C:\\temp\\x and $(id); rm -rf ~", "", "last line")
    _, shown, _ = show(kit, DialogView('Send to "Team"?', lines, 0))
    assert shown.title.props["stringValue"] == 'Send to "Team"?'
    body = shown.body
    assert body.props["string"] == 'Say "hi" to «A»\nC:\\temp\\x and $(id); rm -rf ~\n\nlast line'
    assert body.props["editable"] is False
    assert body.props["selectable"] is True
    assert body.props["richText"] is False


def test_no_lines_means_no_text_field(kit: Kit) -> None:
    _, shown, _ = show(kit, DialogView("Leave this group?", (), 0))
    assert shown.scrolls == []
    assert shown.title.props["stringValue"] == "Leave this group?"


@pytest.mark.parametrize(("count", "lines_high"), [(1, 2), (5, 5)])
def test_the_text_field_grows_with_the_text(kit: Kit, count: int, lines_high: int) -> None:
    _, shown, _ = show(kit, DialogView("Send?", tuple(f"line {n}" for n in range(count)), 0))
    (scroll,) = shown.scrolls
    assert scroll.props["frame"][3] == kit.adapter.LINE_HEIGHT * lines_high


def test_a_long_text_scrolls_inside_a_capped_field(kit: Kit) -> None:
    _, shown, _ = show(kit, DialogView("Send?", tuple(f"line {n}" for n in range(200)), 0))
    (scroll,) = shown.scrolls
    assert scroll.props["frame"][3] == kit.adapter.MAX_TEXT_HEIGHT
    assert scroll.props["hasVerticalScroller"] is True


# The main loop ------------------------------------------------------------------------------


def test_the_main_loop_is_appkit_s_and_stop_takes_the_panel_off_screen(kit: Kit) -> None:
    window, shown, _ = show(kit, DialogView("Send?", ("hello",), 0))
    ran: list[str] = []
    window.call_soon(lambda: ran.append("action"))
    window.call_soon(window.stop)
    window.run()
    assert ran == ["action"]
    assert kit.app_helper.loop_options == {"installInterrupt": False}
    assert kit.app_helper.stopped
    assert shown.panel.ordered_out


def test_stop_before_any_panel_only_ends_the_loop(kit: Kit) -> None:
    window = kit.window()
    window.stop()
    assert kit.app_helper.stopped
    assert FakePanel.made == []


def test_the_helper_drives_the_real_adapter_end_to_end(kit: Kit) -> None:
    # The request, one count update, then the broker closes its side: the panel showed the
    # new count, was taken off screen, and nothing was answered.
    stdin = io.StringIO(
        json.dumps({"title": "Send?", "lines": ["hello"], "waiting": 1})
        + "\n"
        + json.dumps({"waiting": 4})
        + "\n"
    )
    stdout = io.StringIO()
    assert run_helper(stdin, stdout, kit.window) == 0
    shown = Shown(FakePanel.made[-1])
    assert shown.waiting.props["stringValue"] == "4 more waiting"
    assert shown.panel.ordered_out
    assert [json.loads(line) for line in stdout.getvalue().splitlines()] == [{"event": "shown"}]
