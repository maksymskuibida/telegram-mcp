"""The AppKit panel behind :mod:`telegram_mcp.confirm.window`: a thin adapter, imported only in
the dialog helper process (tests never import it).

Everything it shows comes from a :class:`DialogView`: the title, the text in a read-only
scrolling field, the "N more waiting" line and the buttons with their keys. It decides
nothing itself. The panel floats above other windows and the helper is brought to the front,
so the dialog appears in front of whatever the person is doing (NFR3)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import objc
from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSBackingStoreBuffered,
    NSBezelStyleRounded,
    NSButton,
    NSFloatingWindowLevel,
    NSFont,
    NSMakeRect,
    NSPanel,
    NSScreen,
    NSScrollView,
    NSTextField,
    NSTextView,
    NSWindowStyleMaskClosable,
    NSWindowStyleMaskTitled,
)
from Foundation import NSObject
from PyObjCTools import AppHelper

from telegram_mcp.confirm.dialog import Choice
from telegram_mcp.confirm.window import (
    APP_TITLE,
    CLOSE_CHOICE,
    DENY_ALL_BUTTON,
    ESCAPE_CHOICE,
    Button,
    DialogView,
    NoWindow,
)

WIDTH = 520.0
MARGIN = 20.0
BUTTON_WIDTH = 96.0
BUTTON_HEIGHT = 32.0
TITLE_HEIGHT = 54.0
WAITING_HEIGHT = 18.0
LINE_HEIGHT = 17.0
MAX_TEXT_HEIGHT = 280.0

_press: Callable[[Choice], None] = lambda choice: None  # noqa: E731
_choices: dict[int, Choice] = {}


class _Panel(NSPanel):  # type: ignore[misc]
    def canBecomeKeyWindow(self) -> bool:
        return True

    def cancelOperation_(self, sender: Any) -> None:
        """Escape closes the dialog as a Deny (FR1.4)."""
        _press(ESCAPE_CHOICE)


class _Target(NSObject):  # type: ignore[misc]
    def pressed_(self, sender: Any) -> None:
        _press(_choices.get(int(sender.tag()), "deny"))

    @objc.typedSelector(b"Z@:@")  # type: ignore[untyped-decorator]
    def windowShouldClose_(self, sender: Any) -> bool:
        """The close button answers Deny; the helper ends the panel itself."""
        _press(CLOSE_CHOICE)
        return False


class AppKitWindow:
    def __init__(self) -> None:
        self._app = NSApplication.sharedApplication()
        if not NSScreen.screens():
            raise NoWindow("no desktop session: there is no screen to show the dialog on")
        self._app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
        self._target = _Target.alloc().init()
        self._panel: Any = None
        self._waiting: Any = None
        self._buttons: dict[Choice, Any] = {}

    def show(self, view: DialogView, on_press: Callable[[Choice], None]) -> None:
        global _press
        _press = on_press
        text_height = 0.0
        if view.lines:
            text_height = min(MAX_TEXT_HEIGHT, max(LINE_HEIGHT * 2, LINE_HEIGHT * len(view.lines)))
        height = MARGIN + BUTTON_HEIGHT + 12 + WAITING_HEIGHT + 8 + text_height + 10
        height += TITLE_HEIGHT + MARGIN
        panel = _Panel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, WIDTH, height),
            NSWindowStyleMaskTitled | NSWindowStyleMaskClosable,
            NSBackingStoreBuffered,
            False,
        )
        panel.setTitle_(APP_TITLE)
        panel.setLevel_(NSFloatingWindowLevel)
        panel.setHidesOnDeactivate_(False)
        panel.setDelegate_(self._target)
        content = panel.contentView()
        inner = WIDTH - 2 * MARGIN

        title = NSTextField.wrappingLabelWithString_(view.title)
        title.setFont_(NSFont.boldSystemFontOfSize_(13))
        title.setFrame_(NSMakeRect(MARGIN, height - MARGIN - TITLE_HEIGHT, inner, TITLE_HEIGHT))
        content.addSubview_(title)

        if view.lines:
            scroll = NSScrollView.alloc().initWithFrame_(
                NSMakeRect(
                    MARGIN, height - MARGIN - TITLE_HEIGHT - 10 - text_height, inner, text_height
                )
            )
            scroll.setHasVerticalScroller_(True)
            scroll.setBorderType_(1)
            body = NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, inner, text_height))
            body.setEditable_(False)
            body.setSelectable_(True)
            body.setRichText_(False)
            body.setFont_(NSFont.systemFontOfSize_(12))
            body.setString_(view.text)
            scroll.setDocumentView_(body)
            content.addSubview_(scroll)

        waiting = NSTextField.labelWithString_(view.waiting_text or "")
        waiting.setFrame_(NSMakeRect(MARGIN, MARGIN + BUTTON_HEIGHT + 12, inner, WAITING_HEIGHT))
        waiting.setHidden_(view.waiting_text is None)
        content.addSubview_(waiting)
        self._waiting = waiting

        for tag, spec in enumerate((*view.buttons, *self._missing(view))):
            button = NSButton.alloc().initWithFrame_(
                NSMakeRect(
                    WIDTH - MARGIN - (tag + 1) * BUTTON_WIDTH - tag * 8,
                    MARGIN,
                    BUTTON_WIDTH,
                    BUTTON_HEIGHT,
                )
            )
            button.setTitle_(spec.label)
            button.setBezelStyle_(NSBezelStyleRounded)
            button.setKeyEquivalent_(spec.key)
            button.setTag_(tag)
            button.setTarget_(self._target)
            button.setAction_("pressed:")
            _choices[tag] = spec.choice
            self._buttons[spec.choice] = button
            content.addSubview_(button)
        self._buttons["deny_all"].setHidden_(view.waiting == 0)
        panel.setDefaultButtonCell_(self._buttons["deny"].cell())
        panel.center()
        self._panel = panel
        self._app.activateIgnoringOtherApps_(True)
        panel.makeKeyAndOrderFront_(None)
        panel.makeFirstResponder_(self._buttons["deny"])

    @staticmethod
    def _missing(view: DialogView) -> tuple[Button, ...]:
        """Deny all is always built, so a count update can show it; hidden at 0."""
        return () if DENY_ALL_BUTTON in view.buttons else (DENY_ALL_BUTTON,)

    def set_waiting(self, view: DialogView) -> None:
        self._waiting.setStringValue_(view.waiting_text or "")
        self._waiting.setHidden_(view.waiting_text is None)
        self._buttons["deny_all"].setHidden_(view.waiting == 0)

    def call_soon(self, action: Callable[[], None]) -> None:
        AppHelper.callAfter(action)

    def run(self) -> None:
        AppHelper.runEventLoop(installInterrupt=False)

    def stop(self) -> None:
        if self._panel is not None:
            self._panel.orderOut_(None)
        AppHelper.stopEventLoop()
