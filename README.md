# telegram-mcp

Use your own Telegram account from Claude Code. Claude can read your chats, search messages,
look up people and download files freely. Every action that changes anything — sending,
editing, deleting, forwarding, reacting, pinning, creating or leaving chats, invite links,
admin rights, your profile, file sends — and every marking as read runs only after **you**
press **Allow** in a confirmation dialog on your Mac. Each Allow runs exactly one action.

Everything runs locally on your Mac. Your Telegram session is kept in the macOS Keychain and
never leaves the machine except to talk to Telegram.

> This version is for trying out, not for daily use. Some behaviour is only checked by
> automated tests so far; see [What is not verified yet](#what-is-not-verified-yet).

## Contents

- [Requirements](#requirements)
- [Install](#install)
- [Log in](#log-in)
- [Using it](#using-it)
- [The confirmation dialog](#the-confirmation-dialog)
- [What the dialog does not protect against](#what-the-dialog-does-not-protect-against)
- [Folder settings](#folder-settings)
- [Status and the activity log](#status-and-the-activity-log)
- [Log out](#log-out)
- [Update or roll back](#update-or-roll-back)
- [Upgrading to 0.2.0](#upgrading-to-020)
- [Uninstall](#uninstall)
- [What is not verified yet](#what-is-not-verified-yet)
- [Troubleshooting](#troubleshooting)

## Requirements

- **macOS**, used from its desktop (the confirmation dialog needs your logged-in desktop
  session; over SSH every write is refused). Other systems are refused.
- **Claude Code**, in the terminal or in the desktop app's Code tab, with its `claude`
  command line on your `PATH` ([install Claude Code](https://code.claude.com/docs/en/setup)).
- **[uv](https://docs.astral.sh/uv/getting-started/installation/)**, which brings `uv` and
  `uvx`. uv installs Python 3.12 and the exact pinned packages the first time the tool runs;
  nothing else is needed.
- **Your own Telegram `api_id` and `api_hash`**, from
  [my.telegram.org](https://my.telegram.org) → API development tools. The tool ships no app
  credentials.

## Install

Run this in your terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/maksymskuibida/telegram-mcp/v0.2.0/install.sh | sh
```

To install a specific release tag instead:

```bash
curl -fsSL https://raw.githubusercontent.com/maksymskuibida/telegram-mcp/v0.2.0/install.sh | sh -s -- --tag vX.Y.Z
```

What the script does, in order:

1. **Checks**, and changes nothing if one fails: the machine is a Mac; `uv`, `uvx` and
   `claude` are on your `PATH` (it names whatever is missing and where to get it); the tag has
   the form `vMAJOR.MINOR.PATCH`.
2. **Reads** what Claude Code has installed (`claude plugin marketplace list --json` and
   `claude plugin list --json`).
   - Already installed at this tag: it says so and changes nothing.
   - Installed at another tag: it first checks with `git ls-remote` that the tag exists on
     GitHub (if it does not, or GitHub cannot be reached, it refuses and changes nothing), then
     removes that copy and installs this one.
   - A marketplace named `telegram-mcp` added from somewhere else (a local folder, another
     repository): it refuses and changes nothing; run `--uninstall` first.
3. **Installs** the plugin for your user, pinned to the tag:
   `claude plugin install telegram-mcp --marketplace maksymskuibida/telegram-mcp#<tag> --scope user`,
   then checks that Claude Code reports exactly that tag.
4. **Prepares the Python packages** by running `telegram-mcp --version` once, exactly as the
   MCP server is started, so uv has every package cached before Claude Code's first call. If
   this fails you get a warning only; the plugin is installed.
5. **Prints the next steps**, including an alias for the `telegram-mcp` command.

The script exits 0 when it is done or had nothing to do, 1 when a step failed (the message
says which, and how to get back to where you were), and 2 when it refused.

The plugin registers its MCP server, named `telegram`, by itself: there is no MCP
configuration to write. Start a new Claude Code session and run `/mcp`; `telegram` is listed
with its tools (they appear to Claude as `mcp__plugin_telegram-mcp_telegram__tg_…`). The plugin
installs **no hooks**: nothing of it runs when Claude uses its own shell, file or search tools.

### Without the script

The script runs only documented Claude Code commands. To do the same by hand:

```bash
claude plugin install telegram-mcp --marketplace maksymskuibida/telegram-mcp#v0.2.0 --scope user
```

This skips the checks and the first run, so the first call in Claude Code may take several
seconds while uv downloads its packages.

### The `telegram-mcp` command

Login, logout, status and the log command run in **your own terminal, never inside Claude
Code**. The install script prints a line like this one, with your plugin folder filled in; add
it to `~/.zshrc`:

```bash
alias telegram-mcp='uvx --quiet --constraints "<plugin folder>/constraints.txt" --from "<plugin folder>" telegram-mcp'
```

It runs the exact version Claude Code uses, with the pinned packages. The plugin folder
changes when you move to another tag; the script prints the new line each time.

## Log in

```bash
telegram-mcp login        # asks: phone number or QR code
telegram-mcp login --qr   # QR code straight away
```

- **Phone:** it asks for `api_id`, `api_hash` (hidden), your phone number, the code Telegram
  sends, and your two-step password (hidden) if you have one. Before the code it says where
  Telegram sent it; when Telegram offers another way, pressing Enter with no code asks for it
  that way.
- **QR code:** it asks for `api_id` and `api_hash`, then draws a QR code in the terminal. Scan
  it in Telegram on your phone: Settings → Devices → Link Desktop Device. Codes refresh by
  themselves; login gives up after three minutes.

The session, `api_id` and `api_hash` are stored as three items of the Keychain service
`telegram-mcp`, and nowhere else. Login exits 0 when you are logged in (or nothing changed),
1 when it failed and 2 when the Keychain is unavailable.

## Using it

Ask Claude in plain words: "list my unread chats", "what did Anna write yesterday", "send
'running late' to my Saved Messages". Reads run straight away, ask nothing and never mark
anything as read.

For anything that changes something, the call itself shows the confirmation dialog on your
Mac and waits for your answer; Claude does not ask in the chat. Some actions ask a choice
first, in the chat (delete for everyone or only for you, basic group or supergroup). The full
list of what each dialog says, and the rules, is in
[docs/confirmation-rules.md](docs/confirmation-rules.md).

## The confirmation dialog

The dialog comes from the tool's own background process, in front of your other windows.
It shows:

- **What will happen**, in your terms: the action and the chat or person by name, with its id
  so that two chats with the same name, or a chat with no name, are told apart, for example
  `Send this message to «Anna» (user, id 123456789)?`.
- **The text, file or messages** it covers: the message text exactly as it will be sent (line
  breaks kept, hidden characters shown as `[U+XXXX]`), a file's path, name and size, and for a
  forward or delete of several messages how many and which ones. A long text is cut, with
  "… (N more characters)" at the end.
- **"N more waiting"** when other writes wait behind it, updated while it is open.

Its buttons:

- **Allow** runs this one action, exactly as shown. It has no key: no key alone ever allows.
- **Deny** is the default: **Return** presses it, and **Escape** or closing the window counts
  as Deny too. Nothing happens, and for 60 seconds the same call is refused without a new
  dialog, unless you tell Claude in the chat to try again.
- **Deny all** (only while others wait) denies this write and every one the dialog counted as
  waiting. Each of them is told "too many open confirmations: the person declined all waiting
  writes".

Other rules:

- A dialog left unanswered for **120 seconds** counts as a Deny (Claude is told the time ran
  out). The 120 seconds start when the dialog appears.
- Dialogs come **one at a time**, in the order the calls arrived. At most **10** can be open at
  once (the one on screen and nine waiting); an 11th call is refused straight away, so Claude
  cannot pile them up.
- If Claude gives up on a call (it was cancelled, or ran out of time), its dialog closes and the
  action never runs, even if you press Allow at that moment.
- If no dialog can be shown (no logged-in desktop, for example over SSH), every write is
  refused and Claude is told why. Nothing is sent.
- If you lowered Claude Code's tool-call limit (`MCP_TOOL_TIMEOUT`), the dialog always ends 10
  seconds before it; under 40 seconds every write is refused with a message saying how to raise
  it.

## What the dialog does not protect against

These risks remain, and you accepted them by choosing this design:

- **Software that can control your screen could press Allow.** That includes Claude's
  computer-use tool once you grant it the app that shows the dialog (Python), and AppleScript
  or other automation with Accessibility permission. Do not give such access to Python or the
  terminal Claude runs in, and watch what Claude runs.
- **Claude can read the tool's own files.** Nothing hides the data folder any more: Claude can
  read `broker.secret` (the key to the background process) and the activity log (which never
  holds your session or `api_hash`). With the key it can call the read tools through the
  background process directly, without any prompt, just as it can through the MCP tools. Only
  writes are confirmed, and only in the dialog.

## Folder settings

The tool keeps its own files in `~/Library/Application Support/telegram-mcp/` (the data
folder, mode 0700). Two settings choose where files go; put them in
`~/Library/Application Support/telegram-mcp/config.toml`:

```toml
outbox_dir = "~/Downloads/telegram-mcp/outbox"   # files Claude may send (default)
downloads_dir = "~/Downloads/telegram-mcp"       # where downloads are saved (default)
```

- Only a file inside `outbox_dir` can be sent, up to 2000 MiB (a photo up to 10 MB). Put a file
  there yourself, then ask Claude to send it; after your Allow it uploads in the background.
- Downloads go into `downloads_dir` only, never replacing a file, up to 4000 MiB, in the
  background. A transfer stops only after 60 s with no progress.
- Each value is an absolute path or starts with `~`, lies inside your home folder, contains no
  link, and does not overlap the data folder. A refused `outbox_dir` stops file sends only; a
  refused `downloads_dir` stops downloads only. Missing folders are created with mode 0700.

## Status and the activity log

```bash
telegram-mcp status
```

prints whether you are logged in (and as whom), whether the background connection is running,
and how many Claude sessions use it. It exits 0 when logged in, 1 when Telegram could not be
reached and 2 when not logged in.

Every tool call, dialog, decision (allowed, declined, declined all, timed out, dropped, could
not be shown) and result is written to the activity log,
`~/Library/Application Support/telegram-mcp/activity.log` (mode 0600). Secrets are never
written to it. When it would pass 10 MB it is rotated to `activity.log.1`, and older files move
up to `activity.log.4`; the oldest is deleted.

```bash
telegram-mcp log                # every entry, oldest first
telegram-mcp log --lines 50     # the last 50
telegram-mcp log --follow       # keep printing new entries (Ctrl-C to stop)
telegram-mcp log --json         # one JSON object per line
```

The log command only reads the files. To delete the log:

```bash
rm ~/Library/Application\ Support/telegram-mcp/activity.log*
```

## Log out

```bash
telegram-mcp logout          # asks "Log out of Telegram as …? [y/N]"
telegram-mcp logout --yes
```

It ends the session at Telegram and deletes the three Keychain items. Any open dialog closes
and nothing it held is sent. If Telegram does not answer, this Mac is still logged out, and it
tells you how to end the session from another device (Settings → Devices).

## Update or roll back

A release is a git tag `vX.Y.Z`. To move to another release, newer or older, run that
release's own install script (replace both `vX.Y.Z` with the tag):

```bash
curl -fsSL https://raw.githubusercontent.com/maksymskuibida/telegram-mcp/vX.Y.Z/install.sh | sh -s -- --tag vX.Y.Z
```

The script removes the installed copy and installs the tag you named; your login, settings and
log stay. Rolling back is the same command with the previous tag. Update the `telegram-mcp`
alias with the line the script prints, and start a new Claude Code session.

## Upgrading to 0.2.0

- **The question box in the chat is gone.** Writes are now confirmed in a dialog on your Mac,
  shown by the tool itself inside the call; Claude no longer asks you in the chat first.
- **The guard hook is gone.** The plugin no longer runs anything before Claude's own shell,
  file, search or subagent calls, so it never refuses ordinary work in other projects.
- **Reinstall the plugin** with the install command above, then start a new Claude Code
  session. A 0.1.0 hook still running against the new background process is refused with
  "this telegram-mcp plugin and its background process do not match; reinstall the plugin".
  Questions that were still open in 0.1.0 are not carried over: the next write simply shows a
  dialog.

## Uninstall

1. Log out first, so the session is removed from the Keychain and ended at Telegram:
   `telegram-mcp logout`
2. Remove the plugin and its MCP server:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/maksymskuibida/telegram-mcp/v0.2.0/install.sh | sh -s -- --uninstall
   ```

3. Optionally delete the data folder (settings and activity log):
   `rm -rf ~/Library/Application\ Support/telegram-mcp`
4. Remove the `telegram-mcp` alias from `~/.zshrc`.

If you skipped step 1, the uninstall tells you how to delete the three Keychain items with
`security delete-generic-password`; end the session in Telegram under Settings → Devices.

## What is not verified yet

Some behaviour can only be checked in a real Claude Code client on a real Mac with a real
account: the tool name prefix, that the dialog appears in front within 2 seconds from the
terminal and from the desktop app, the Keychain prompt under `uvx`, and the install and
uninstall on a real machine. Each is listed, with what has been checked so far, in
[docs/real-client-checks.md](docs/real-client-checks.md).

## Troubleshooting

- **The first call is slow right after installing, with no network.** uv needs to download
  Python and the pinned packages once. Connect, then run the install command again (it
  prepares them) or any `telegram-mcp` command.
- **No dialog appears and writes are refused with "no confirmation dialog could be shown".**
  The background process cannot reach your desktop, for example in a Claude Code session over
  SSH. Use Claude Code on the Mac itself.
- **The dialog appears behind other windows.** Please report it; the release check in
  [docs/real-client-checks.md](docs/real-client-checks.md) holds a release when this happens.
  An unanswered dialog still times out after 120 seconds, so nothing is sent unseen.
- **macOS asks whether `python` may use the Keychain items.** The items were written by an
  earlier run of the tool, possibly under another Python that uv installed. Choose
  **Always Allow** for the tool to use them; with **Deny** the tool reports the Keychain as
  unavailable. (Whether and when this prompt appears is not verified yet.)
- **"Another login is already running in a terminal."** (from `login`) or **"A login is
  running in another terminal."** (from `status` and `logout`). A `telegram-mcp login` is still
  open somewhere. Finish or cancel it (Ctrl-C), then try again.
- **`telegram-mcp` fails with a path error after an update or an uninstall.** The alias in
  `~/.zshrc` still names the old plugin folder. Replace it with the line the install script
  printed for the new tag (or remove it after an uninstall).
- **The install stops while cloning from GitHub** on a Mac with no GitHub SSH key. Claude Code
  may try SSH first; tell git to use HTTPS for GitHub, then run the install again:
  `git config --global url."https://github.com/".insteadOf git@github.com:` (whether this is
  needed is not verified yet).
- **Two Claude Code sessions at once** (say, the terminal and the desktop app) share one
  Telegram connection through one background process, and their dialogs come one at a time;
  you do not need to close either. The background process stops by itself after 10 minutes
  without calls.
- **Tools answer `no_session`.** You are not logged in, or the session was ended from another
  device: run `telegram-mcp login`.
- **The install script refuses because of another marketplace named `telegram-mcp`.** You
  installed it from a local folder or another repository. Run the script with `--uninstall`,
  then install again.

Contributors: see [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) and
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
