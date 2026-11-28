# Development

## Requirements

- macOS (the tool supports macOS only).
- [uv](https://docs.astral.sh/uv/) 0.12 or later on `PATH`. `uv` installs Python 3.12 or later
  and the locked dependencies; nothing else is needed.
- [shellcheck](https://www.shellcheck.net/) for the shell scripts (`brew install shellcheck`).
- For a real login: your own Telegram `api_id` and `api_hash` from
  [my.telegram.org](https://my.telegram.org). The package ships no app credentials.

## Run the checks

From the repository root:

```bash
uv sync --locked
uv run ruff check
uv run ruff format --check
uv run mypy --strict src tests scripts
shellcheck install.sh
uv run pytest --cov=telegram_mcp --cov-branch --cov-report=term-missing --cov-fail-under=90
uv run python scripts/check_constraints.py
uv run pip-audit -r constraints.txt --disable-pip --no-deps
```

CI runs the same steps on every pull request and push to `main`, plus a gitleaks scan of the
full history. The 90% coverage floor is never lowered to make a change pass.

Tests never reach Telegram. Every test uses the in-memory `FakeGateway`, and a test that makes
Telethon open a connection fails. Tests get their own temporary home folder under `/tmp`, an
in-memory keyring, and, for the processes they start, a file keyring inside that temporary
home, so no test reads or writes your real Keychain or data folder.

The confirmation logic (`consent.py`), the confirmation queue (`confirm/queue.py`) and the
broker's approval path were written test-first, and every branch of them is covered.

No test ever shows a window. Every write is confirmed in a dialog the broker opens itself: it
starts the dialog helper, `python -m telegram_mcp.confirm.window`, writes the request to it as
one JSON line and reads back the button pressed. The tests stand in for that dialog at three
levels:

- **In-process:** `tests/support/dialogs.py` has a `FakeDialog` that the broker tests hand to
  the broker in place of the real one; it records what each dialog showed and every waiting
  count sent to it, and answers as the test scripts it (`allow`, `deny`, `deny_all`, no answer
  until the broker gives up, an answer the test gives later, no dialog at all, or a dialog that
  goes away unanswered). With the script used up it answers `deny`.
- **As a process:** `tests/support/fake_dialog_helper.py` speaks the helper's protocol on
  standard input and output and answers as `TELEGRAM_MCP_TEST_DIALOG_ANSWER` says. Tests that
  start the broker as a process point it at that stand-in with
  `TELEGRAM_MCP_TEST_DIALOG_COMMAND`; the broker accepts that override only in a test run on
  the fake gateway with a temporary home folder, so a stand-in can never allow a real write.
- **The panel itself:** the helper's protocol loop is tested with a stand-in window
  (`tests/test_confirm_window.py`), and the AppKit panel in `confirm/appkit.py` is loaded with
  stand-ins for `objc`, `AppKit`, `Foundation` and `PyObjCTools` (`tests/test_confirm_appkit.py`)
  to check its buttons, keys and text. Tests never import the real AppKit.

The install script `install.sh` is tested in `tests/test_install_script.py` as a real process:
each test puts stub `claude`, `uv`, `uvx`, `git` and `uname` programs first on `PATH` (then
only `/usr/bin:/bin`, for `osascript` and the shell's own tools). The `claude` stub keeps the
marketplace and plugin state in a JSON file, applies install, uninstall and marketplace remove
to it and records every call, and the `uvx` stub records the package warm-up (one
`telegram-mcp --version` run, so `uvx` has the packages cached before the first call). No test
runs the real `claude`, `uv` or `uvx`. Coverage does not measure shell, so every exit path of
the script has its own test instead.

## Dependencies

Direct dependencies are pinned with `==` in `pyproject.toml` and locked in `uv.lock`.
`uvx --from <source>` does not read `uv.lock`, so the plugin also ships `constraints.txt`,
exported from the lock, and runs every command as
`uvx --constraints constraints.txt --from <source> telegram-mcp …`. After changing a
dependency:

```bash
uv lock
uv export --no-hashes --no-dev --no-emit-project --format requirements-txt -o constraints.txt
uv run python scripts/check_constraints.py
```

## Install from a local checkout

The repository is itself a Claude Code plugin and a one-plugin marketplace.

For one session only, without installing anything:

```bash
claude --plugin-dir /path/to/telegram-mcp
```

To install it:

```bash
claude plugin marketplace add /path/to/telegram-mcp
claude plugin install telegram-mcp@telegram-mcp
```

The install script refuses to install over a copy added from a local folder; run
`sh install.sh --uninstall` first.

Then log in once, in a terminal (not inside Claude Code):

```bash
uvx --constraints /path/to/telegram-mcp/constraints.txt --from /path/to/telegram-mcp telegram-mcp login
```

Login asks for `api_id`, `api_hash` (hidden), your phone number, the code Telegram sends, and
the two-step password (hidden) if your account has one. Before the code it says where
Telegram sent it; when Telegram offers another way, Enter with no code asks for it that way.
The session is stored in the macOS Keychain only.

## Commands

| Command | Started by | Exit codes |
|---|---|---|
| `telegram-mcp login` | you, in a terminal | 0 ok, 1 failed with a message, 2 refused (Keychain unavailable, wrong platform) |
| `telegram-mcp serve` | Claude Code (the plugin's MCP server) | |
| `telegram-mcp broker` | the other commands, on demand | |
| `python -m telegram_mcp.confirm.window` | the broker, once per confirmation dialog | 0 answered or closed by the broker, 2 malformed request, 3 no window can be shown (no desktop session) |

## Cut a release

A release is a semantic-version tag `vX.Y.Z` on `main`, cut by hand once the checks pass.
Rolling back is installing the previous tag with the install script.

1. On a branch, set the new version in the four places `tests/test_release_version.py`
   checks: `version` in `pyproject.toml`, `__version__` in `src/telegram_mcp/__init__.py`,
   `version` in `.claude-plugin/plugin.json` and in the plugin entry of
   `.claude-plugin/marketplace.json`. Then set `DEFAULT_TAG` in `install.sh` and every
   `vX.Y.Z` in the README's install commands to the new tag; the same test checks them.
   `tests/test_smoke.py` also names the version. Run `uv lock` so the lock records it.
2. Run the checks above; all must pass.
3. Open a pull request, wait for CI, squash-merge it.
4. Tag the merge commit on `main` and push the tag:

   ```bash
   git switch main && git pull
   git tag -a vX.Y.Z -m "telegram-mcp vX.Y.Z"
   git push origin vX.Y.Z
   ```

5. Write the release notes on GitHub from the squashed commits since the previous tag
   (`git log --oneline vPREVIOUS..vX.Y.Z`).
6. Install the tag on your own Mac with the README's command and run the manual smoke test in
   [real-client-checks.md](real-client-checks.md); record what you checked there.

Fixed paths and the Keychain service name change only together with a migration step in
`install.sh`.

## Real-client checks

Some behaviour can only be checked in a real Claude Code client on a real Mac, some with a real
account: that the confirmation dialog appears in front of other windows within 2 s, its keys
on a real screen, the tool name prefix, how Claude Code handles a write call that waits for the
dialog, and the Keychain prompt under `uvx`. They are listed, with what has been checked so
far, in [real-client-checks.md](real-client-checks.md). Before each release, run
the manual smoke test there on your own account.
