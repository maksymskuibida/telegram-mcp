"""The `telegram-mcp` command (C7, NFR7.1, NFR10.1)."""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from telegram_mcp import __version__, cli


@pytest.fixture(autouse=True)
def restore_umask() -> object:
    previous = os.umask(0o022)
    os.umask(previous)
    yield
    os.umask(previous)


def test_every_command_checks_the_platform_first(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    commands = (
        ["serve"],
        ["broker"],
        ["login"],
        ["login", "--qr"],
        ["logout"],
        ["status"],
        ["log"],
    )
    for command in commands:
        with pytest.raises(SystemExit) as exited:
            cli.main(command)
        assert exited.value.code == 2
    assert capsys.readouterr().err.count("telegram-mcp runs on macOS only") == len(commands)


def test_the_umask_is_private_after_start(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["log"]) == 0
    current = os.umask(0o077)
    assert current == 0o077
    assert "Nothing has been logged yet" in capsys.readouterr().out


def test_unknown_commands_and_the_removed_hook_command_are_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # FR2.2, FR3.1: the hook command is gone with the question box and the guard.
    removed = (["hook", "approval-pre"], ["hook", "approval-post"], ["hook", "guard"])
    for argv in (["logoff"], ["logout", "--force"], *removed, []):
        with pytest.raises(SystemExit) as exited:
            cli.main(argv)
        assert exited.value.code == 2
    with pytest.raises(SystemExit) as shown:
        cli.main(["--version"])
    assert shown.value.code == 0
    assert f"telegram-mcp {__version__}" in capsys.readouterr().out


def test_the_module_runs_as_a_program(home: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "telegram_mcp.cli", "--version"],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == f"telegram-mcp {__version__}"


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["login"], {"qr": False}),
        (["login", "--qr"], {"qr": True}),
        (["logout"], {"yes": False}),
        (["logout", "--yes"], {"yes": True}),
        (["log"], {"lines": None, "follow": False, "json": False}),
        (["log", "--lines", "5", "--follow", "--json"], {"lines": 5, "follow": True, "json": True}),
    ],
)
def test_the_person_commands_parse_their_options(argv: list[str], expected: dict[str, Any]) -> None:
    args = vars(cli.build_parser().parse_args(argv))
    assert {key: args[key] for key in expected} == expected


@pytest.mark.parametrize("bad", ["0", "x", "-3", "1.5"])
def test_a_bad_lines_value_fails_with_the_usage_and_exit_1(
    bad: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exited:
        cli.main(["log", "--lines", bad])
    assert exited.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith("usage: telegram-mcp log")
    assert "--lines" in err


def test_each_person_command_runs_its_own_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    from telegram_mcp import log_reader, login, session_commands

    calls: list[tuple[str, Any]] = []

    def recorder(name: str, code: int, pick: Callable[..., Any]) -> Callable[..., int]:
        def record(*args: Any, **kwargs: Any) -> int:
            calls.append((name, pick(*args, **kwargs)))
            return code

        return record

    monkeypatch.setattr(login, "run_login_command", recorder("login", 0, lambda p, qr: qr))
    monkeypatch.setattr(session_commands, "run_logout", recorder("logout", 0, lambda p, t, y: y))
    monkeypatch.setattr(session_commands, "run_status", recorder("status", 2, lambda p, t: None))
    monkeypatch.setattr(log_reader, "run_log", recorder("log", 0, lambda p, options: options))
    assert cli.main(["login", "--qr"]) == 0
    assert cli.main(["logout", "--yes"]) == 0
    assert cli.main(["status"]) == 2
    assert cli.main(["log", "--lines", "3"]) == 0
    assert calls == [
        ("login", True),
        ("logout", True),
        ("status", None),
        ("log", log_reader.LogOptions(lines=3)),
    ]


def test_log_and_help_open_no_socket(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], home: Path
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("no socket may be opened")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(asyncio, "open_unix_connection", refuse)
    assert cli.main(["log"]) == 0
    assert "Nothing has been logged yet" in capsys.readouterr().out
    for argv in (["--help"], ["log", "--help"], ["status", "--help"]):
        with pytest.raises(SystemExit) as shown:
            cli.main(argv)
        assert shown.value.code == 0
    assert not (home / "Library").exists()
