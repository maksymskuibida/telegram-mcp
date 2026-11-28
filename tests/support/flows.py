"""The person's side of the confirmation for tests whose broker runs as its own process.

Such a broker, on the fake gateway in a test home, runs ``support/fake_dialog_helper.py`` in
place of the window helper (``conftest.py`` names it). The helper answers as
``TELEGRAM_MCP_TEST_DIALOG_ANSWER`` says and appends each dialog it was asked to show to the
file ``TELEGRAM_MCP_TEST_DIALOG_RECORD`` names. A broker reads both when it starts, so a test
sets them before the first call."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

SEND = "tg_messages_send"
ANSWER_ENV = "TELEGRAM_MCP_TEST_DIALOG_ANSWER"
RECORD_ENV = "TELEGRAM_MCP_TEST_DIALOG_RECORD"


def answer_dialogs(monkeypatch: pytest.MonkeyPatch, answer: str, record: Path) -> None:
    """Every dialog of the broker processes this test starts answers ``answer``."""
    monkeypatch.setenv(ANSWER_ENV, answer)
    monkeypatch.setenv(RECORD_ENV, str(record))


def shown_dialogs(record: Path) -> list[dict[str, Any]]:
    """What each dialog showed, in order: its title, lines and waiting count."""
    if not record.exists():
        return []
    return [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]
