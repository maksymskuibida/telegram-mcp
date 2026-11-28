# Real-client checks

Automated tests cover the code against a fake Telegram, a stand-in dialog and an in-process
MCP client. These checks need a real Claude Code client on a real Mac, and some a real Telegram
account. Each row records what was actually run; anything not run is **not verified**.

The safety of a write rests on the broker's own dialog: with no Allow pressed in it, nothing is
sent, whatever a client sends to the broker (automated tests cover every socket method and
client kind). What only a real Mac can show is that the dialog reaches the person, in front of
their other windows (check 1).

**The dialog's time limit and the client's.** A dialog stays open at most 120 s. That figure
assumes the AI client waits longer for a tool call than the dialog does. The MCP server can see
the client's limit only through `MCP_TOOL_TIMEOUT` in its own environment: when that is set, the
dialog closes 10 s before it, and under 40 s every write is refused with no dialog. Claude Code's
default limit is far above 120 s, so the dialog's own limit applies. If a client gives up on a
call sooner than that and the server cannot see its limit, the only effect is that the dialog
closes early, when the client cancels the call: the write is dropped and never sent. (A client
that stops waiting without cancelling the call leaves the dialog open until its own limit; an
Allow pressed then still sends, and the client never sees the result; check 6 covers what
Claude Code does.)

| # | Check | Date | Client | Claude Code | Permission mode | Outcome |
|---|---|---|---|---|---|---|
| 1 | **Release check (NFR3).** In the manual smoke test, one message sent from Claude Code in the terminal and one from the desktop app's Code tab: each time the dialog is visible **in front of other windows within 2 s** of the call, and Allow sends the message. If the dialog shows but not in front, **hold the release** and record the result here (an unanswered dialog still times out, so nothing is sent unseen). | | | | | **Not verified.** |
| 2 | The dialog's keys on a real Mac: Return presses Deny, Escape and the close button deny, no key presses Allow; Deny all appears only while another write waits, and "N more waiting" changes while the dialog is open | | | | | **Not verified.** The protocol and the key mapping are covered by automated tests; the AppKit panel was built and its buttons pressed off screen, but never shown to a person. |
| 3 | Over SSH (no logged-in desktop session), a write is refused with "no confirmation dialog could be shown" and nothing is sent | | | | | **Not verified.** The refusal path is covered by automated tests with a stand-in helper. |
| 4 | The prefix Claude Code gives this plugin's MCP tools (expected `mcp__plugin_telegram-mcp_telegram__`) | 2026-11-11 | none (plugin not installed in a client) | 2.1.317 | n/a | **Not verified.** Seen only indirectly: this machine's Claude Code 2.1.317 names other plugins' tools `mcp__plugin_<plugin>_<server>__<tool>`, and `claude plugin validate` accepts this plugin with no errors. |
| 5 | Claude calls a write once and waits for the dialog, without asking in the chat first and without reading the wait as a failure | | | | | **Not verified.** The tool descriptions and the server's instructions say so. |
| 6 | A write call left open longer than 2 minutes in Claude Code (moved to a background task) still delivers its result, and cancelling the call in Claude Code closes the dialog | | | | | **Not verified.** Closing on cancel is covered by automated tests. |
| 7 | One broker connection per MCP server session against one per call | 2026-11-11 | automated test (in-process MCP client) | n/a | n/a | **Verified by automated test, not in a real client.** The server keeps one connection for the session; median 0.16 ms per call over 30 calls on the fake gateway. |
| 8 | Whether a later `uvx` run gets a macOS prompt when it reads the Keychain items | | | | | **Not verified** (needs a real login). |
| 9 | The versions installed by `uvx` equal the lock (now with `pyobjc-core` and `pyobjc-framework-cocoa` on macOS) | 2026-11-11 | none (the plugin's `uvx` command run from a terminal) | n/a | n/a | **Verified outside Claude Code for 0.1.0.** `uvx --constraints constraints.txt --from .` with an empty uv cache: 42 pinned packages, none different from `constraints.txt`, none missing, none extra. Not repeated for 0.2.0. |
| 10 | A text at the dialog's cut (1,500 characters, 40 lines) is readable, and the "… (N more characters)" line shows | | | | | **Not verified.** |
| 11 | On a Mac with uv and Claude Code, the README's install command installs the plugin at the tag, and a new terminal session lists the `telegram` server and its tools in `/mcp` and no hooks in `/hooks`; the package warm-up finishes | | | | | **Not verified.** The script is tested against a stub `claude` command line only. |
| 12 | After that install, a session in the desktop app's Code tab lists the same tools | | | | | **Not verified.** |
| 13 | Running the install command again for the same tag says nothing changed; running it with a newer tag moves the MCP server to that tag (`claude plugin list` shows the new version, `/mcp` the new server) | | | | | **Not verified.** The script is tested against a stub `claude` command line only. |
| 14 | `--uninstall` removes the plugin and its MCP server from Claude Code, and after `telegram-mcp logout` the three Keychain items are gone | | | | | **Not verified.** The script is tested against a stub `claude` command line only. |
| 15 | On a Mac with no GitHub SSH key (and github.com not in `known_hosts`), the install command still clones the repository (Claude Code falls back to HTTPS), with no GitHub account needed | | | | | **Not verified.** A real install on a machine with GitHub SSH access cloned via SSH first. If it fails without SSH, the README's troubleshooting gives the `insteadOf` setting. |
| 16 | After upgrading from 0.1.0, Claude's ordinary calls in another project (`Glob ~/Library/Application Support/*`, `du -sh ~/Library/Application\ Support/*`) are not refused by this plugin | | | | | **Not verified in a client.** The plugin ships no hooks (automated test). |

## Manual smoke test (before each release)

On your own account, in a real Claude Code session with the plugin installed:

1. `telegram-mcp login` in a terminal. Paste the `api_hash` at the hidden prompt. Check that
   before asking for the code it says where Telegram sent it and whether another way is
   offered (and, when one is, that Enter with no code asks for it that way). It ends with
   `Logged in as …`.
2. Ask Claude to list your chats. Time it with the broker already running (target 5 s) and from
   a cold start (target 10 s). Check that exactly one chat, your own, has `saved_messages`
   true and the name "Saved Messages", and that no dialog appears.
3. Ask Claude to send a message to yourself (Saved Messages) by chat id. Check that the dialog
   appears **in front, within 2 s** (check 1), reads `Send this message to your Saved Messages
   (id …)?` with the full text, and that Claude did not ask in the chat first. Press **Deny**
   (or Return) and check nothing was sent and Claude was told `declined`.
4. Ask again with a different text, press **Allow**, and check exactly one message arrives.
   Repeat 3 and 4 from the desktop app's Code tab.
5. Ask Claude to send two messages at once (for example to two chats in one turn): the first
   dialog says "1 more waiting" and shows **Deny all**; press it and check neither is sent.
6. Leave a dialog unanswered for 2 minutes: it closes and Claude is told `timed_out`.
7. Read `~/Library/Application Support/telegram-mcp/activity.log` and check the call, the
   confirmation, each decision (`allowed`, `declined`, `declined_all`, `timed_out`) and the
   result are there, with no session or api_hash in it.
8. Right after a Deny, ask Claude to send the same message again: it must be told `declined`
   with no new dialog. Then say in the chat that it may try again: the dialog appears again.
9. With a chat that has unread messages, check it twice through the real gateway's unread
   check and mark (`tg_chats_mark_read`): the dialog names the right count, and after Allow
   only the messages counted are read in the Telegram app.

### The full catalogue

The real gateway's calls for the rest of the catalogue are tested only against a stubbed
Telethon client. Before a release, on your own account, with a test group and a test channel you
own, check each of these once (time the reads against the 5 s target, the lookup by title
against 10 s). After every read, check in the Telegram app that the chat it read is still
unread.

10. **Reads:** `tg_folders_list` (your custom folders appear after the main list and the
    archive); `tg_chats_info` on a person, a basic group, a supergroup, a channel and your Saved
    Messages; `tg_chats_resolve` by an exact title, a title two chats share (candidates, no
    choice), a partial title, an `@username` and a `t.me/` link; `tg_messages_read` with the
    default 50, with `before_id` and with a forum `topic_id`; `tg_messages_pinned`;
    `tg_messages_search` in one chat and across chats; `tg_topics_list`; `tg_members_list`
    with each filter; `tg_contacts_list` (phone numbers present); `tg_users_info` by id and by
    username (bio present); `tg_profile_get` (no session or privacy fields).
11. **Message writes,** each confirmed once in its dialog and done once: edit one of your
    messages, react, pin and unpin, forward two messages (the dialog names both), delete one
    only for you and one for everyone.
12. **Chat writes:** create a topic in your forum, create a channel and a group with one member,
    join a public chat by `@username` and a private one by invite link, edit a group's title,
    description and photo (a picture in the outbox), create an invite link with an expiry and a
    limit, give a member one admin right, leave the group.
13. **Profile:** change your bio and back, set a profile photo from the outbox.
14. **Files:** send a 20 MB file from the outbox: after one dialog the call returns a
    `transfer_id` at once; follow it with `tg_transfers_list` (with `wait_seconds`) until it is
    `done` and the file is in the chat, with no second dialog. There is no 30 s requirement: it
    may take as long as it moves. Replace the file while its dialog is open, press Allow, and
    check nothing is sent; try a file outside the outbox and a link to `activity.log` in the
    outbox (both refused, with no dialog).
15. **Downloads:** download a photo, a video and a file with no name; download the same one
    twice (the second is `name (1).ext`). Download a large file (several hundred MB) and follow
    it to `done`; the file appears under its name only at the end. Download the photo of a
    channel post whose picture is a link preview: it lands in the downloads folder as a photo.
16. **Cancel and stop:** start a large download and cancel it with `tg_transfers_cancel`: it
    ends `cancelled` and no file is left in the downloads folder. Start a large send and run
    `telegram-mcp logout` while it moves: nothing is sent to the chat (log in again
    afterwards). Start a large download and end the broker hard (`kill -9` with the pid from
    `telegram-mcp status`): the next broker start removes the `.telegram-mcp-*.part` file.
17. Read `activity.log`: every call and result is there, a file is named by path, name and
    size only, a created invite link and a joined invite link show `t.me/+…`, and no session or
    `api_hash` appears.
