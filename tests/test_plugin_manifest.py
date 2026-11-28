"""The Claude Code plugin files (BR9.1, C6, NFR1.6), and the regression test for the reported
bug: the plugin ran a guard hook before Claude's own Bash, Read, Glob and other calls in every
project, and refused ordinary work there (FR3.1, FR3.2, NFR4, NFR5)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
PINNED_RUN = [
    "--quiet",
    "--constraints",
    "${CLAUDE_PLUGIN_ROOT}/constraints.txt",
    "--from",
    "${CLAUDE_PLUGIN_ROOT}",
    "telegram-mcp",
]


def load(relative: str) -> Any:
    return json.loads((ROOT / relative).read_text())


@pytest.mark.parametrize(
    "relative",
    [
        ".claude-plugin/plugin.json",
        ".claude-plugin/marketplace.json",
        ".mcp.json",
    ],
)
def test_every_plugin_file_is_valid_json(relative: str) -> None:
    assert isinstance(load(relative), dict)


def test_the_plugin_and_marketplace_name_one_plugin_from_this_folder() -> None:
    plugin = load(".claude-plugin/plugin.json")
    marketplace = load(".claude-plugin/marketplace.json")
    assert plugin["name"] == "telegram-mcp"
    assert [(p["name"], p["source"]) for p in marketplace["plugins"]] == [("telegram-mcp", "./")]
    version = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M)
    assert version is not None
    assert plugin["version"] == version[1]


PUBLIC_REPOSITORY = "https://github.com/maksymskuibida/telegram-mcp"


def test_the_marketplace_entry_carries_the_plugin_version() -> None:
    plugin = load(".claude-plugin/plugin.json")
    (entry,) = load(".claude-plugin/marketplace.json")["plugins"]
    assert entry["version"] == plugin["version"]


def test_the_plugin_points_to_the_public_repository() -> None:
    plugin = load(".claude-plugin/plugin.json")
    assert plugin["homepage"] == PUBLIC_REPOSITORY
    assert plugin["repository"] == PUBLIC_REPOSITORY
    assert "telegram" in plugin["keywords"]
    # A licence field names a licence file; the repository has none yet.
    assert "license" not in plugin or any(ROOT.glob("LICEN[CS]E*"))


def test_the_description_says_writes_are_confirmed_in_a_dialog() -> None:
    # FR4.3
    description = load(".claude-plugin/plugin.json")["description"]
    assert "dialog" in description
    assert "question box" not in description
    (entry,) = load(".claude-plugin/marketplace.json")["plugins"]
    assert "question box" not in entry.get("description", "")


def test_the_server_runs_the_pinned_versions() -> None:
    servers = load(".mcp.json")["mcpServers"]
    assert list(servers) == ["telegram"]
    assert servers["telegram"]["command"] == "uvx"
    assert servers["telegram"]["args"] == [*PINNED_RUN, "serve"]
    assert (ROOT / "constraints.txt").is_file()


# The reported bug (FR3.1, FR3.2, NFR4, NFR5) -------------------------------------------------

CLAUDES_OWN_TOOLS = [
    "Bash",
    "Monitor",
    "Read",
    "Write",
    "Edit",
    "MultiEdit",
    "NotebookEdit",
    "Glob",
    "Grep",
    "Task",
    "Agent",
    "WebFetch",
]


def shipped_hook_configs() -> list[dict[str, Any]]:
    """Every hook configuration the plugin ships: ``hooks/hooks.json`` and a ``hooks`` entry in
    the plugin manifest (inline, or naming more files)."""
    configs: list[dict[str, Any]] = []
    default = ROOT / "hooks" / "hooks.json"
    if default.exists():
        configs.append(json.loads(default.read_text()))
    declared = load(".claude-plugin/plugin.json").get("hooks")
    for item in declared if isinstance(declared, list) else [declared]:
        if isinstance(item, dict):
            configs.append(item)
        elif isinstance(item, str):
            configs.append(json.loads((ROOT / item).read_text()))
    return configs


def hooks_matching(config: dict[str, Any], tool: str) -> list[str]:
    """The event names whose matcher reaches ``tool`` (an empty or ``*`` matcher reaches all)."""
    found = []
    for event, entries in config.get("hooks", config).items():
        for entry in entries if isinstance(entries, list) else []:
            matcher = entry.get("matcher", "") if isinstance(entry, dict) else ""
            if matcher in ("", "*") or re.fullmatch(matcher, tool):
                found.append(event)
    return found


def test_no_hook_is_registered_for_claudes_own_tools() -> None:
    for config in shipped_hook_configs():
        for tool in CLAUDES_OWN_TOOLS:
            assert hooks_matching(config, tool) == [], tool


def test_the_plugin_ships_no_hooks_at_all() -> None:
    # FR2.2, FR3.2: writes are confirmed in the broker's dialog; nothing runs on Claude's calls.
    assert shipped_hook_configs() == []
    assert not (ROOT / "hooks").exists()
    assert "hooks" not in load(".claude-plugin/plugin.json")


def test_the_regression_check_catches_the_old_guard_hook() -> None:
    # The check above must fail on the hooks file that caused the bug.
    old = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "mcp__plugin_telegram-mcp_telegram__tg_messages_send", "hooks": []},
                {"matcher": "|".join(CLAUDES_OWN_TOOLS), "hooks": []},
            ],
            "PostToolUse": [{"matcher": "AskUserQuestion", "hooks": []}],
        }
    }
    for tool in CLAUDES_OWN_TOOLS:
        assert hooks_matching(old, tool) == ["PreToolUse"], tool
    assert hooks_matching({"hooks": {"PreToolUse": [{"hooks": []}]}}, "Glob") == ["PreToolUse"]
    assert hooks_matching(old, "TodoWrite") == []
