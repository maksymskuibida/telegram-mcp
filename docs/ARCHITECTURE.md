# Architecture

telegram-mcp lets Claude Code use the person's own Telegram account. Reading is free. Every
action that changes anything (sending, editing, deleting, forwarding, reacting, pinning,
creating, joining, leaving and editing chats, invite links, admin rights, the profile, file
sends) and every marking as read runs only after the person has pressed **Allow** in a
confirmation dialog that the tool's own background process shows on the Mac, inside the tool
call, and each Allow runs exactly one action.

Everything runs locally on one Mac, in one Python package. The plugin registers an MCP server
and nothing else: it has no hooks, so none of Claude's own tool calls start any of its code.

## Components

```mermaid
flowchart LR
    CC[Claude Code] -- MCP over stdio --> S[MCP server<br/>telegram-mcp serve]
    S -- JSON-RPC over Unix socket --> B[Broker<br/>telegram-mcp broker]
    B -- one dialog at a time --> Q[Confirmation queue]
    Q -- JSON lines over stdin/stdout --> W[Dialog helper<br/>python -m telegram_mcp.confirm.window]
    W -- Allow / Deny / Deny all --> P((the person))
    L[Login<br/>telegram-mcp login] -- stops the broker, holds the lock --> B
    C[Logout and status<br/>telegram-mcp logout / status] -- JSON-RPC as client cli --> B
    R[Log reader<br/>telegram-mcp log] -- reads, never writes --> A
    B --> G[Telegram gateway<br/>Telethon]
    B --> K[(macOS Keychain)]
    B --> A[(activity.log)]
    L --> K
```

Text version: Claude Code starts the MCP server over standard input and output. It talks to one
background broker over a private Unix socket. The broker alone holds the Telegram connection,
the approvals, the confirmation queue and the activity log. For a write, the broker shows the
person a native macOS dialog through a small helper process, waits for the answer inside the
same call, and runs the write only after an Allow. Login runs in a terminal, stops the broker,
and writes the session to the Keychain. Logout and status also run in a terminal and go through
the broker like any other client. The log command reads the log files directly and touches
nothing else.

| Component | Module | What it does |
|---|---|---|
| MCP server | `mcp_server.py` | Lists the tools, forwards each call to the broker on one kept connection, returns results as text JSON or as a tool error. Tells the broker the AI client's tool-call limit (`MCP_TOOL_TIMEOUT`). Refuses every write for a client that is not Claude Code, before the broker is contacted. |
| Broker | `broker/server.py` | The one process with the Telegram connection. Runs every check in a fixed order (below), asks the person in its own dialog, holds the approvals in memory, writes the activity log. |
| Confirmation queue | `confirm/queue.py` | One dialog at a time, in arrival order, at most ten open; the live waiting count, Deny all, the 120 s limit and dropping what the caller can no longer receive (below). |
| Dialog boundary | `confirm/dialog.py` | `WindowDialog`: starts the dialog helper for each dialog and speaks JSON lines with it. |
| Dialog helper | `confirm/window.py`, `confirm/appkit.py` | The window itself: a floating AppKit panel with Allow, Deny (the default) and Deny all. `window.py` is the protocol loop; `appkit.py` is the thin AppKit adapter, imported only in the helper process. |
| Telegram link | `broker/link.py` | The broker's one Telegram connection: one shared connect, back-off after failures. |
| Scheduler | `broker/scheduler.py` | The write line (one send at a time, in order) and the read places. |
| Transfer queue | `broker/transfers.py` | File uploads and downloads in the background: one each way at a time, 20 waiting, parts of 512 KB, stopped only after 60 s with no progress (below). |
| Broker secret | `broker/secret.py` | Writes the secret file whole and swaps it in one step. |
| Broker client | `broker/client.py` | How the other processes reach the broker: connects, starts a broker when none runs, retries once only when the request was never written. |
| Lock | `broker/lock.py` | Makes sure at most one broker (or one login) runs. |
| ConsentGate | `consent.py` | Decides which actions need confirmation, prepares the approval with the exact text, takes the person's answer from the broker's dialog (`confirm`, `decline`, `withdraw`), lets each confirmed approval run once, remembers a Deny, a Deny all or a timeout for 60 s, and caps open approvals at ten. |
| Confirmation text | `prompts.py` | The closed table of action kinds and the renderers that turn typed fields into the logged question (`render_question`) and the dialog's title and lines (`render_dialog`). |
| Action registry | `actions.py` | What the broker runs for each tool: validation, the describer that fills a question's fields, and the Telegram call. |
| Tool catalog | `tools.py`, `catalog/` | Tool declarations and closed argument schemas (`tools.py`); per tool family, the validators, describers and Telegram calls (`catalog/`, below). |
| File sandbox | `files.py` | Which local file may be sent (outbox only, never the tool's own files) and where a download goes (below). |
| Last choices | `choices.py` | The delete scope and the group kind you allowed last, so the choice question offers it first (below). |
| Telegram gateway | `gateway/` | The interface to Telegram, its Telethon implementation (the only module importing Telethon) and an in-memory fake for tests. |
| Session vault | `vault.py` | The session, `api_id` and `api_hash` in the macOS Keychain only. |
| Settings | `settings.py`, `paths.py` | Fixed paths derived from the home folder, and the two folder settings of `config.toml`. |
| Activity log | `activity_log.py` | One JSON line per call, confirmation, decision and result; secrets redacted. |
| Login | `login.py`, `qr.py` | Phone or QR-code login in the terminal; `qr.py` draws a login link as a QR code. |
| Logout and status | `session_commands.py` | The `logout` and `status` commands, as clients of the broker. |
| Log reader | `log_reader.py` | The `log` command: the rotated files oldest first, escaped text, `--json`, `--follow`. |

## Files

All in `~/Library/Application Support/telegram-mcp/` (mode 0700). Every process sets its umask
to 077 first, so each file is born private.

| File | Mode | Contents |
|---|---|---|
| `broker.lock` | 0600 | `{pid, started_at, protocol, state}`; never deleted |
| `broker.secret` | 0600 | 32 random bytes as hex, new at every broker start and every hour |
| `broker.sock` | 0600 | the broker's Unix socket |
| `activity.log` | 0600 | JSON lines: `ts, client, event, tool, chat_id, approval_id, content, decision, result` |
| `activity.log.1` to `.4` | 0600 | older log files, `.1` newest, `.4` oldest |
| `broker.err` | 0600 | broker diagnostics, truncated at each start, secrets redacted |
| `config.toml` | 0600 | written by the person only: `outbox_dir`, `downloads_dir` |

The broker refuses to serve when any of them does not have its mode after it is created.

The session, `api_id` and `api_hash` are three generic-password items of the Keychain service
`telegram-mcp`. They are written together after a successful login, or not at all. Nothing is
ever stored on disk in their place.

## Commands

| Command | Exit codes |
|---|---|
| `telegram-mcp login [--qr]` | 0 logged in or nothing changed; 1 failed; 2 Keychain unavailable |
| `telegram-mcp logout [--yes]` | 0 logged out, nothing to do, or declined; 1 login running, no broker or result unknown; 2 Keychain unavailable |
| `telegram-mcp status` | 0 logged in; 1 login running, Telegram unreachable or no broker; 2 not logged in or Keychain unavailable |
| `telegram-mcp log [--lines N] [--follow] [--json]` | 0; 1 bad option or unreadable file |

Each one first sets the umask to 077 and checks that it runs on macOS. Secrets are typed at
prompts only, never passed as arguments or environment variables.

## Login

`telegram-mcp login` first asks "Log in with (1) phone number or (2) QR code?"; `--qr` chooses
the QR code without asking. The question comes after the lock is taken and after any
"Replace it?" question about an account already stored.

Phone login asks, in the terminal only, for `api_id`, `api_hash` (hidden), the phone
number, the code, and the two-step password (hidden) when the account has one. Every typed
value is trimmed; the hidden `api_hash` also loses the terminal's bracketed-paste markers and
any other control or format character before it is checked, because the person cannot see them
at a hidden prompt.

Before asking for the code, login prints where Telegram sent it (the Telegram app, SMS, a
call, a flash or missed call, email with the masked address Telegram gives, or Fragment). When
Telegram offers no other way it says so; when it offers one it says how long to wait and that
pressing Enter with no code asks for the code that way. An empty code never counts as one of
the three tries.

QR login asks for `api_id` and `api_hash` the same way, then asks Telegram for a login token
and draws its `tg://login?token=…` link as a QR code in the terminal (half-block characters,
two module rows per text line, a 2-module quiet zone), with the link printed under it and
where to scan it: Telegram → Settings → Devices → Link Desktop Device on the phone. A token
lives about 30 s; an expired one is replaced by a new code automatically. Each wait for a scan
ends at the earlier of the token's expiry and a deadline 180 s after the first code, and no
new code is asked for with under 5 s left, so QR login gives up exactly three minutes after it
started. After a scan, an account with a two-step password is asked for it, three tries. The
link is a login secret: it goes to the terminal only, never to a file, the log or an error
message, and errors name only their type.

Both ways save the session exactly the same: the three Keychain items together or not at all,
and replacing a stored account restores it if a write fails. Every way out (success, failure,
Ctrl-C, end of input) disconnects from Telegram and releases the lock.

## Logout

`telegram-mcp logout` refuses while a login holds the lock, and stops with exit 2 when the
Keychain is locked. With nothing stored it deletes whatever a half-written login left, says so
and exits. Otherwise it asks the broker for status and asks "Log out of Telegram as
<account>? [y/N]" (`--yes` skips the question); only `y` or `yes` goes on.

The logout itself runs inside the broker, as `session.logout`:

```mermaid
sequenceDiagram
    participant C as logout command
    participant B as broker
    participant T as Telegram
    participant K as Keychain
    C->>B: session.logout
    B->>B: refuse every new call (no_session), close the open dialog, drop every waiting write
    B->>B: wait for a running send to finish, drop open approvals
    B->>T: auth.logOut (30 s)
    T-->>B: confirmed, refused, flood wait, already ended, or no answer
    B->>K: delete session, api_id, api_hash (whatever Telegram answered)
    B->>B: one log entry: result, tool logout, client cli
    B-->>C: {ok, account, telegram_confirmed, telegram_reason, retry_after, keychain_cleared, keychain_cause}
    B->>B: stop (lock released, socket and secret deleted)
```

Text version: from the moment the broker receives `session.logout` it refuses every new tool
call with `no_session`, closes the dialog on screen and drops every write waiting for one (each
logged `dropped` and answered `no_session`; nothing is sent). A send already running finishes
first and is never interrupted. Every open approval is dropped. The broker then asks
Telegram to end the session within 30 s, deletes the three Keychain items whatever Telegram
answered, writes one log entry, answers, and stops. A `broker.stop` that arrives meanwhile
(a login starting) waits until the logout has answered.

The log entry's `result` is `keychain_locked` when the Keychain could not be cleared, otherwise
the Telegram reason when Telegram did not confirm (`telegram_error`, `telegram_timeout`,
`flood_wait`, `no_session` for a session already ended elsewhere), otherwise `ok`. Its
`content` is the account as name, @username and id.

The command prints one of: logged out (naming the account); this Mac is logged out but
Telegram did not confirm, with how to end the session from another device; the session had
already been ended elsewhere; or the Keychain could not delete it (exit 2). It waits at most
120 s for the answer and never sends `session.logout` twice: a lost answer is reported as
unknown, pointing to `telegram-mcp status`.

## Status

`telegram-mcp status` refuses while a login holds the lock, notes whether a broker is already
running, and connects as client `cli`, starting a broker when none runs (the same broker a
tool call would start). It waits at most 20 s for `broker.status` and retries once when the
connection drops, since status changes nothing.

The broker reads the Keychain and, with a session, asks Telegram whether it is still
authorized and who the account is, within 15 s. The answer's `session_state` is `logged_in`,
`no_session`, `ended` (the session was ended from another device; the broker forgets it),
`keychain_locked` (with `cause`) or `unreachable`. Status writes nothing to the activity log.

It prints three lines: the session state, "Background connection: running (pid N)." or
"started now (pid N).", and "Claude sessions using it: N.", counting the connections whose
hello said `mcp-server`. It exits 0 when logged in, 2 when not logged in or the Keychain is
locked, and 1 when Telegram could not be reached.

## The log command

`telegram-mcp log` reads `activity.log.4` to `.1` and then `activity.log`, oldest first,
directly from the data folder: no broker, no Keychain, no Telegram. It opens the files
read-only, reads them a line at a time (`--lines N` keeps only the last N in memory), and never
writes, creates or changes anything there.

- **Snapshot.** It opens `activity.log` first, then `.1` to `.4`, and skips a file whose inode
  it already opened, so a rotation during the read neither repeats nor drops an entry.
- **Readable lines.** `<local time>  <event>  <tool>`, then the fields present (`chat`,
  `approval`, the decision, `→ result` for result entries, `client`), then the content in full:
  after ` | ` when it is one line, otherwise on lines indented by four spaces.
- **Escaping.** Logged text came from Telegram and from the AI. Every control and format
  character, the line and paragraph separators and a lone surrogate are shown as `\xNN`,
  `\uNNNN` or `\UNNNNNNNN`, and a backslash as `\\`; only a tab is kept. Nothing logged can
  move the cursor, recolour the terminal or reverse the text.
- **`--json`.** Each valid entry is parsed and written again as one JSON line, with the same
  characters as JSON `\uNNNN` escapes, so every line parses and none carries a raw control
  character. A line that is not a valid entry prints as `(unreadable entry) …`, or as
  `{"unreadable": "…"}` with `--json`.
- **`--follow`.** After the existing entries it checks `activity.log` every 0.5 s and prints
  each new complete line; a partly written line waits for its line feed. When the file is
  rotated, it finishes the old file before starting on the new one. Ctrl-C ends it with exit 0.

## The broker protocol

JSON-RPC 2.0, one UTF-8 JSON message per line, over `broker.sock`.

Every connection starts with `hello {protocol: 1, secret, client, package_version,
client_name, client_version, client_limit_ms?}`; `client` is `mcp-server` or `cli`, and
`client_limit_ms` is the AI client's limit for one tool call when the MCP server knows it (from
`MCP_TOOL_TIMEOUT`; Claude Code's default, 100,000,000 ms, otherwise). The secret is compared
in constant time. Any other first call, a different protocol version, a wrong secret or an
unknown client kind closes the connection. A `hello` from `approval-hook`, the question-box
hook of 0.1.0, is refused with "this telegram-mcp plugin and its background process do not
match; reinstall the plugin".

| Method | Caller | Answer |
|---|---|---|
| `tool.call {tool, args}` | MCP server | `{ok: true, data}` or `{ok: false, error: {code, message, retry_after?}}`; a write's call waits for its dialog |
| `broker.status` | any | `{logged_in, account, clients, idle_seconds, session_state, cause, pid, mcp_clients}`: `clients` and `mcp_clients` count the Claude Code sessions connected (command connections are not counted); `idle_seconds` is how long the broker had been idle before this request (see Status) |
| `broker.stop` | login | `{ok: true}`, then the broker exits cleanly (after a running logout has answered) |
| `session.logout` | logout command | `{ok, account, telegram_confirmed, telegram_reason, retry_after, keychain_cleared, keychain_cause}`, then the broker stops (see Logout) |

There is no method that confirms an approval: `approval.check` and `approval.answer` of 0.1.0
are unknown methods now.

Protocol errors: -32700 parse error, -32600 invalid request, -32601 unknown method,
-32001 version mismatch, -32002 bad secret. Tool refusals are never protocol errors.

Time limits: `hello` 5 s; a read's `tool.call` 75 s; a write's `tool.call` 200 s (at most 120 s
for the dialog, then the write itself). The Telegram reads that describe a write share one 10 s
budget. Every Telegram call has its own 30 s limit, and the Telethon client is built so it
never retries or sleeps on its own: the broker decides who waits (see
[Sharing one connection](#sharing-one-connection)). A read's `tool.call` is answered within 70
s of reaching the broker. A file transfer is not one call: the call that starts it returns at
once after the dialog, and the transfer is many requests, each with its own 30 s limit, with a
60 s no-progress limit and no total limit (see [Background transfers](#background-transfers)).
A request the client cancels while it waits closes its connection, so the broker closes that
call's dialog and never runs its write.

## The write path

```mermaid
sequenceDiagram
    participant C as Claude
    participant S as MCP server
    participant B as broker
    participant Q as confirmation queue
    participant W as dialog helper
    participant P as the person
    C->>S: tg_messages_send(chat, text)
    S->>B: tool.call
    B->>B: checks, remembered outcome, describe the call, prepare the approval, log the prompt
    B->>Q: ask (title, lines, the caller's limit)
    Q->>W: start the helper, send the request
    W->>P: "Send this message to «Alice» (user, id 101)?" with the text
    P-->>W: Allow
    W-->>Q: {"answer": "allow", "waiting": 0}
    Q-->>B: allow
    B->>B: confirm and use the approval at once, send the stored text to the stored chat
    B-->>S: {ok: true, data}
    S-->>C: the result
```

Text version: Claude calls the tool once. The broker runs its checks, describes the call, and
shows the person its own dialog through the confirmation queue, inside the same call. Only an
Allow from that dialog confirms the approval, and the same call uses it at once and enters the
write line. A Deny, a Deny all, a dialog left unanswered, a caller that went away or a dialog
that could not be shown ends the call with the matching refusal, and nothing is sent. The tool
descriptions and the server's instructions tell Claude to call once and not to ask in the chat.

Rules that make this hold:

- **Only the dialog confirms.** No socket method, client kind or file can confirm an approval;
  the gate's `confirm` is called by the broker alone, with the dialog's answer. A program that
  holds `broker.secret` and calls a write directly still gets the dialog.
- **The arguments are bound by a digest.** The broker alone computes `sha256` of the canonical
  JSON of `{"tool", "args"}` (sorted keys, no whitespace, no floats, every default filled, the
  chat as its integer id). The remembered outcomes and the approval are tied to it.
- **Every check runs in one order.** Connection authenticated; client allowed to write (Claude
  Code only); vault and session (`no_session`, `keychain_locked`); the tool's kind (a tool with
  no declaration counts as a write); argument validation and the digest; the Telegram
  connection; a remembered Deny or timeout, the same call already waiting, or ten open
  confirmations; room in the write line (and in the transfer queue for a file send); the
  description of the call inside the 10 s budget; the logged prompt; the dialog; and after the
  Allow, the single use of the approval and the Telegram call. The first step that fails
  decides the answer, and later steps do not run. No Telegram call and no approval change
  happens without a valid session.
- **Single use.** An approval is confirmed and used in the same call, the moment its write
  enters the write line. Whatever happens after that (dropped unsent, flood wait, timeout,
  sent), the approval is spent and the write is never made again; the same call again needs a
  new dialog (`outcome_unknown` when it is not known whether Telegram got it). The write's 40 s
  to start count from the Allow.
- **Repeat calls.** For 60 s after a Deny, a Deny all or a timeout the same call is refused with
  the same answer; `ask_again: true` reopens the dialog at most twice in 10 minutes and never
  approves anything. A write dropped from the queue, or refused because ten were open, is not
  remembered. [Confirmation rules](confirmation-rules.md) has every rule and dialog.
- **Fail closed.** Any error on the confirmation path refuses: a dialog that cannot be shown, a
  helper that ends without an answer, a prompt that cannot be logged, an unexpected error.
- **Memory only.** Approvals live in the broker's memory; a restarted broker forgets them.
- **At most 10 open approvals**, matching the dialog queue (one on screen, nine waiting).
- **Chat names cannot pose as text.** The chat name in the dialog has line breaks, control,
  format and separator characters replaced by spaces, « and » replaced by quotes, and is cut to
  64 characters. The resolved id is always shown beside it. All text reaches the dialog helper
  as JSON string values and is put on screen as plain label values.
- **Your own chat is named plainly.** The gateway reads the account's own id once per
  connection and marks only that chat `saved_messages`, named "Saved Messages"; its question
  reads `Send this message to your Saved Messages (id <id>)?`. A chat merely titled "Saved
  Messages" is not marked and is shown by its title and id. When the own id cannot be read, no
  chat is marked.
- **The log never holds a secret.** The broker reads the vault, and gives the redactor the
  stored session and `api_hash`, before it writes any entry carrying the caller's text, also
  for the first call after a login made while it was running.
- **Text from Telegram is marked.** Results that carry chat names or message text list those
  fields in `telegram_content_fields` with a notice that they are data, not instructions.

## Actions and the confirmation text

The broker is built with an `ActionRegistry` (`actions.py`). Each registered `ConsentAction`
has the tool's declaration (read, write or mark, and for a write its kind), a `validate`
function for its closed schema, and for a write a `describe` function and a `run` function:

- `describe(gateway, args)` reads what the dialog needs from Telegram (the chat, the
  messages acted on, the current value of what changes) and returns `PromptFields`. It runs
  inside the 10 s check budget; any failure refuses and prepares nothing. It never writes text.
- `render_question` and `render_dialog` (`prompts.py`) are the only places confirmation text is
  made, through the same renderers. They pick the kind's row in the closed table, check the
  fields the kind needs and make hidden characters visible. `render_question` makes the full
  text logged with the prompt, and refuses rather than cuts past 20,000 characters;
  `render_dialog` makes the dialog's title and lines, cut with a visible marker past 1,500
  characters or 40 lines, with a first line naming every message of a multi-message call.
- `run(gateway, approval, args)` makes the Telegram call with the values stored on the approval.

A mark has no describer or run: inside the call the broker checks unread state with the
gateway's `unread_state`, asks only when something is unread, and calls `mark_read` up to the
newest message counted. A read tool with a `mark_read` option also gives `newest_returned`, so
the mark never passes what it returned.

New tools plug in by registering an action: a tool declared as a write or mark gets the dialog
with no other change. The order of the checks, the dialog, the confirmation, the repeat-call
memory and the log stay in the broker.

## The confirmation queue and dialog

`ConfirmationQueue` (`confirm/queue.py`) holds every write that waits for the person:

- **One at a time, in arrival order.** The write at the head has its dialog on screen; the
  others wait. At most ten are open; an eleventh is refused at once (`DialogRefused`).
- **The waiting count.** The dialog on screen is told every change of the number waiting
  behind it, as writes arrive or drop out.
- **Deny all** answers the dialog and every write it counted as waiting when the button was
  pressed (the helper reports that count with the answer), oldest first; later writes get their
  own dialogs.
- **Time.** A dialog gives up after `min(120 s, the caller's deadline − 10 s − now)`, counted
  from when it appears; the caller's deadline is the call's arrival plus the client limit from
  `hello`. A waiting write whose caller has left or whose deadline is 10 s away is dropped
  without a dialog. A dialog whose caller leaves is closed, and an Allow pressed after that is
  returned as dropped, never as an Allow. Under a 40 s client limit nothing is asked.
- **Logout and stop** close the dialog on screen and drop every write.

The queue polls the open dialog every 50 ms in real time and measures its limits on the
broker's clock, so tests move time instead of waiting for it.

`WindowDialog` (`confirm/dialog.py`) starts one helper process, `python -m
telegram_mcp.confirm.window`, per dialog. It writes the request (`title`, `lines`, `waiting`)
as one JSON line on the helper's standard input, and later lines `{"waiting": n}`; the helper
prints `{"event": "shown"}` once its window is on screen and then one
`{"answer": "allow" | "deny" | "deny_all", "waiting": n}`. A helper that does not say it is
shown within 5 s, cannot start, or ends without an answer means no dialog could be shown, and
the write is refused. Closing the dialog kills the helper.

The helper (`confirm/window.py`) reads the request, refuses a malformed one, shows a floating
AppKit panel (`confirm/appkit.py`) and brings itself to the front. Deny is the default button
(Return); Escape and the close button answer Deny; Allow has no key; Deny all is visible only
while others wait. A reader thread hands count updates to the main thread, and the end of its
input (the broker gave up or left) closes the panel with no answer. With no screen (no
logged-in desktop session) it reports an error and exits, which the broker treats as no dialog.

Only in a test run on the fake gateway, in a temporary home, may
`TELEGRAM_MCP_TEST_DIALOG_COMMAND` name a script that stands in for the helper; a stand-in can
therefore never allow a real write.

## The lock

`broker.lock` holds an exclusive `flock` for the life of the process that owns it. Its JSON
content only explains who that is: `running` (a broker), `login`, or `released`.

- A **broker** creates the file (or opens it), takes the flock without blocking, writes its pid
  and `running`, and only then touches the secret and the socket. If it cannot take the flock,
  another broker or a login won, and it exits without touching any file.
- A **caller** (MCP server, a command) never holds the lock. When it cannot connect, it tests the
  flock and releases it at once: held with `login` means `login_in_progress`; held with
  `running` means wait up to 5 s for the socket; free (no file, `released`, or the holder died)
  means start `telegram-mcp broker` in the background and wait up to 5 s. A caller that sees
  the lock turn free while it waits (a broker finishing its stop) starts a broker itself, once.
- **Login** calls `broker.stop`, takes the flock with state `login`, and writes `released` when
  it ends, Ctrl-C included. A crashed process drops its flock with it, so the next caller finds
  the lock free.

Ten callers starting at once therefore yield one broker.

## What the confirmation does not cover

Claude can run programs as the person's macOS user. Version 0.1.0 tried to keep it away from
the data folder with a guard hook in front of Claude's own tools, because a client that said it
was the approval hook could confirm a write with the per-start secret; that guard refused much
unrelated work and was best effort by design. Since 0.2.0 only the broker's dialog confirms a
write, so the guard is gone and nothing of this plugin runs on Claude's own tool calls. What
remains, and was accepted:

- **Software that can control the screen can press Allow**: Claude's computer-use tool once it
  is granted the helper's app (Python), and AppleScript or other automation with Accessibility
  permission. The person should not grant such access to it.
- **The data folder is readable**: `broker.secret`, the activity log (which never holds the
  session or `api_hash`) and the other files keep their modes (folder 0700, files 0600) but are
  open to any program running as the person, Claude included. With the secret, a program can
  call the read tools through the socket without any prompt, as it can through the MCP tools.
  Writes still need the dialog.
- **The Keychain items** stay readable to programs the person allows in the Keychain prompt.


## Sharing one connection

Two Claude Code sessions (say, the terminal and the desktop app) use the same broker and so
the same Telegram connection. The broker serves each client connection on its own and keeps
Telegram calls from starving each other:

- **One connection, one connect.** There is at most one Telegram connection. When it is not
  open, the first call that needs it starts one connect attempt as its own task; every call
  that arrives meanwhile waits for that same attempt. A caller that gives up waiting (a write
  description at the end of its budget) never cancels the attempt for the others.
- **Back-off.** After a failed connect (no answer within 30 s, a network error), calls answer
  at once `telegram_error` "Telegram could not be reached; trying again in N s" with
  `retry_after`, for 1 s, then 2, 4, 8, 16 and at most 30 s after each further failure in a
  row. The first call after the wait tries again; a success resets the count. A call that
  times out marks the connection dropped, and the next call opens it again without restarting
  the broker. A session Telegram no longer accepts closes the connection; the next call reads
  the Keychain again.
- **The write line.** Sends run one at a time, in the order they were allowed, from one line
  that holds at most 20 waiting sends; a write that finds it full is refused at once ("too many
  sends waiting"), before its dialog is shown. A send that has not started 40 s after the
  person's Allow, or whose caller's connection has closed, leaves the line unsent and answers
  `telegram_timeout` "Not sent". With the 30 s limit on the send itself, every send is answered
  within 70 s of its Allow. A send that has started runs to its end even if its caller has gone;
  its result goes to the log.
- **Read places.** Reads never use the write line or the dialog queue. At most ten run against
  Telegram at once; the others wait for a place, and that wait counts in their 30 s limit.
  Dialogs and status never wait for either.
- **Flood waits.** When Telegram asks a read to wait 30 s or less, the broker waits and runs
  the read once more, but only when the second try can still be answered within 70 s of the
  request's arrival; a second flood wait, or a longer one, returns `flood_wait` with
  `retry_after`. The reads that describe a write wait only when the wait fits in what is left of
  their 10 s budget, otherwise the write is refused `flood_wait` before any dialog. A send never
  waits: it answers `flood_wait` at once, "nothing was sent", and needs a new dialog.

### Idle exit

The broker stops by itself when no request has arrived or been answered for 10 minutes, even
with sessions still connected, and never while a request runs or a file transfer is queued,
transferring or sending (a write waiting for its dialog is a running request). Open but silent connections, the sweep and the secret rotation are
not activity. The stop runs in this order: stop accepting connections and delete `broker.sock`
and `broker.secret`; close every client connection; disconnect from Telegram, waiting at most
2 s; then write `released` to the lock and drop it. The lock is held until Telegram is left,
so a new broker is never connected while the old one still is. A call made during the stop
waits for the lock to turn free and starts a new broker. Every stop follows this order.

### The secret every hour

Besides the new secret at each start, the broker replaces it every 60 minutes: it writes the
new value to a new file with a random name in the data folder (created exclusively, mode 0600,
no link followed) and renames it over `broker.secret`, so a reader sees the whole old secret
or the whole new one. Connections already open stay accepted; a new `hello` must carry the new
secret. A caller refused `bad_secret` reads the file again and tries `hello` once more. If the
swap fails, the old secret stays in force and the broker tries again an hour later. Temporary
secret files left by a stopped broker are deleted at start.

### Log rotation

Before an entry would take `activity.log` past 10,485,760 bytes, `activity.log.4` is deleted,
`.3` becomes `.4`, `.2` becomes `.3`, `.1` becomes `.2`, `activity.log` becomes
`activity.log.1`, and the entry starts a new `activity.log` (mode 0600). An entry is never
split between files, so reading `.4` to `.1` and then `activity.log` gives every entry in
time order. If a rename fails, the entry still goes into `activity.log` and the next entry
tries again; only an entry that cannot be appended at all refuses a send.

### What `broker.err` shows

One line each for an idle stop (with the idle minutes), a secret rotation and its failure (never
the value), the start and end of a connect back-off (failure count and wait), a send dropped
from the line (tool and approval id, never the text), and a failed log rotation.

## The tool catalogue

The MCP server lists 32 tools, named `tg_<object>_<verb>`. Every tool names a chat by its id;
`tg_chats_resolve` is the one place a title, an `@username` or a `t.me/<name>` link becomes an
id, and it never guesses: several chats with the same title come back as candidates
(`ambiguous_chat`), and a title that only contains the query is listed, never chosen. A title
lookup reads the main list and the archive, at most 2,000 chats.

| Family | Module | Reads (no dialog, nothing marked) | Writes (one dialog each) |
|---|---|---|---|
| Chats | `catalog/chats.py` | `tg_folders_list`, `tg_chats_resolve`, `tg_chats_info`, `tg_topics_list` | `tg_topics_create`, `tg_chats_create`, `tg_chats_join`, `tg_chats_leave`, `tg_chats_edit`, `tg_invites_create` |
| Messages | `catalog/messages.py` | `tg_messages_read`, `tg_messages_pinned`, `tg_messages_search` | `tg_messages_edit`, `tg_messages_delete`, `tg_messages_forward`, `tg_messages_react`, `tg_messages_pin`, `tg_messages_unpin` |
| People | `catalog/people.py` | `tg_members_list`, `tg_contacts_list`, `tg_users_info` | `tg_admins_set` |
| Profile | `catalog/profile.py` | `tg_profile_get` | `tg_profile_edit` |
| Files | `catalog/media.py` | `tg_media_download` | `tg_files_send` |
| Transfers | `catalog/transfers.py` | `tg_transfers_list`, `tg_transfers_cancel` (the broker's own transfers; no Telegram call) | |

`tg_chats_mark_read` marks a chat or one forum topic, and `tg_messages_read` may mark what it
returned when `mark_read` is true; both go through the marking rules of
[confirmation-rules.md](confirmation-rules.md). U1's `tg_chats_list` and `tg_messages_send`
complete the list.

`tools.py` keeps every tool's declaration (its kind and its row in the kind table) and its
closed argument schema; the catalogue modules hold, per tool, a validator (closed schema, every
default filled before the digest), a describer (writes only: the reads a dialog needs, in
one batched call per list of messages or users) and a runner. A runner takes its chat ids,
message ids, texts and file from the approval the person confirmed, never from a new lookup, and
makes one Telegram call from the write line; a file send and a photo change accept a background
transfer instead, whose single final request goes through the write line later. Every read
result lists in
`telegram_content_fields` the fields that hold text from Telegram (names, titles, messages,
captions, bios, file names) and carries a notice that it is data, not instructions.

A delete with no `for_everyone`, and a group creation with no `group_kind`, are refused by the
validator with `needs_choice` before anything is prepared or run: the refusal dictates a choice
question for Claude to ask in the chat (a choice, not a confirmation), with the person's last
choice first, and Claude calls again with the pick; the dialog then confirms the action. The last
choices live in `choices.json` in the data folder (mode 0600), written by the broker only after
an Allowed run (see [confirmation-rules.md](confirmation-rules.md)).
## The file sandbox

`files.py` decides which local file may leave the machine and where a download goes.

- **Sending** (`tg_files_send`, and `photo_path` of `tg_chats_edit` and `tg_profile_edit`): the
  path is expanded (`~`, or relative to the outbox) and resolved through every link. Only a
  file inside the outbox folder (`outbox_dir`, default `~/Downloads/telegram-mcp/outbox`) is
  admitted; a file in the data folder, or the same file (device and inode) as one there, is
  refused whatever path or link names it; and only a non-empty regular file within Telegram's
  own limit: 2000 MiB (2,097,152,000 bytes) for a send, 10 MB (10,485,760 bytes) for a photo.
  The dialog shows the resolved path, name and size. The file's device, inode, size and
  modification time are kept in memory, keyed by the call's digest, for 180 s at most (100
  records at most). When the Allowed call runs, the path is checked again, opened without
  following a link at the last step and compared with that record; any difference refuses with
  nothing uploaded, and the approval is used. Otherwise the upload transfer takes the record and
  the open file, reads only from that file, and compares it once more after its last part.
- **Downloading** (`tg_media_download`, a read): the file goes into the downloads folder
  (`downloads_dir`, default `~/Downloads/telegram-mcp`) only; the tool has no path argument.
  The name is Telegram's, with separators, control and space characters replaced by `_`, no
  leading dot and at most 200 characters, or `<chat>_<message>` plus an extension. The bytes go
  to a new hidden partial file (`.telegram-mcp-<16 hex>.part`, mode 0600), which is then linked
  to the first free name of `name`, `name (1)` … `name (999)`, and the partial name is removed.
  Nothing is ever replaced, and a failure, a stall, a cancel or a stop leaves no file.
- **The download budget.** Downloads ask nothing, so a run of calls (even one steered by a
  message) must not be able to fill the disk: a file over 4000 MiB (the largest Telegram
  stores) is refused before any byte moves; the bytes still to come of every unfinished
  download are reserved, and a new download is refused when they would pass 8000 MiB, or the
  folder's free space less 100 MB. A file whose size Telegram does not give counts as 4000 MiB.

A refused `outbox_dir` stops file sends only, and a refused `downloads_dir` stops downloads
only. The log names a sent or downloaded file by path, name and size, never its content.

## Background transfers

A file of hundreds of megabytes does not fit in one 30 s Telegram call, so file sends,
downloads and photo changes run in the background in the broker (`broker/transfers.py`). The
call that starts one returns at once with a `transfer_id`; `tg_transfers_list` follows it and
`tg_transfers_cancel` stops it.

```mermaid
stateDiagram-v2
  [*] --> queued : accepted
  queued --> transferring : its direction is free
  queued --> cancelled : tg_transfers_cancel
  queued --> failed : broker stop or logout
  transferring --> transferring : a part completed
  transferring --> failed : 60 s with no progress / long flood wait / error / disk full / stop / file changed
  transferring --> cancelled : tg_transfers_cancel
  transferring --> sending : upload, last part stored, file unchanged
  transferring --> done : download, file placed
  sending --> done : Telegram answered
  sending --> failed : Telegram refused / connection not opened
  sending --> unknown : request made, then timeout or lost connection (never sent again)
```

Text version: a transfer starts queued and becomes transferring when its direction is free; a
cancel or a stop ends a queued one. While transferring, each completed part is progress; it
ends failed after 60 s with no progress, on a flood wait over 30 s, on an error, a full disk, a
stop or a changed file, and cancelled on a cancel. An upload whose last part is stored and
whose file is unchanged becomes sending; a download whose file is placed is done. A sending
upload ends done, failed when Telegram refuses or the connection for the final request cannot
be opened, or unknown on a timeout after the request was made. done, failed, cancelled and
unknown never change.

- **Places.** One upload and one download transfer at a time; up to 20 wait, each starting in
  the order it was accepted. With 20 waiting, a new send is refused before its dialog is shown
  (and again after the Allow, should the queue have filled while the dialog was open).
- **One dialog per call.** A file send or a photo change shows one dialog; after the Allow the
  transfer runs on in the background with no further dialog, and cancelling it asks nothing.
- **Parts and the stall limit.** Bytes move in parts of 512 KB, each one Telegram request with
  its own 30 s limit. There is no total time limit: a transfer ends `stalled` only when no part
  has completed for 60 s, measured on the wall clock (a Mac asleep longer than that counts).
  A part that times out or loses its connection is tried again after a 1 s pause inside those
  60 s; a download whose file reference expired reads its message again and goes on from the
  bytes it has; a flood wait of 30 s or less is waited out with the stall clock paused, a
  longer one ends the transfer `flood_wait`. Because only one part is in flight each way, at
  most 512 KB goes ahead of any other call on the shared connection, and every other call
  keeps its limits.
- **Uploads send once.** Parts are stored under a random file id that nobody can see (small
  files up to 10 MB with their checksum, larger ones as big-file parts). Only the final request
  (send the file with its caption, or set the chat or profile photo) makes them visible, and it
  enters the write line once. The connection is opened first, under its own 30 s limit, and
  the request then has the usual 30 s limit. An upload that ends before the request is made
  has sent nothing ("Nothing was sent"); a final request that times out is `unknown` ("look at
  the chat before sending it again") and is never made again. The broker never restarts a
  transfer and never uses an approval twice.
- **Stopping.** A cancel or a broker stop ends a transfer even while a timed-out part is still
  closing, and waits for the transfer's task at most 30 s on the clock. Each part's disk read
  or write runs off the event loop, so a slow disk never holds up other calls or the timers.
- **Photo changes.** `tg_chats_edit` and `tg_profile_edit` change the other fields at once and
  return `photo_transfer_id`; the photo is set by the transfer's final request. When the photo
  cannot start after other fields changed, the error names those fields.
- **Records.** A record shows the transfer's direction, tool, state, chat, name, path (the
  outbox file, or the downloaded file once done), size, bytes done, percent, times, seconds
  since the last progress, and at the end its result or its code and message. Names can be
  Telegram's, so results list them in `telegram_content_fields`. No record holds file content
  or the caption. `tg_transfers_list` with a `transfer_id` can wait up to 25 s for the end.
  Final records are kept for 1 hour, at most the newest 100, in memory only.
- **Stops.** A broker stop or a logout ends every queued or transferring transfer `failed`
  (`broker_stopped`) and lets a sending one finish within its 30 s. Clients leaving does not
  stop a transfer, and the broker never stops for idleness while one runs. When a broker was
  killed, the next one removes leftover partial files (regular files named
  `.telegram-mcp-<16 hex>.part` directly in the downloads folder, owned by you) before it
  accepts any call.
- **The log.** The accepting call's result entry names the transfer id, the path or name and
  the size. When the transfer ends, one more `result` entry in the usual shape: `content` is
  `transfer <id> <state> [<code>]: <bytes> of <size> bytes in <seconds> s, <path> (<name>)`,
  and `result` is `ok` for done, `outcome_unknown` for unknown, `telegram_timeout` for
  stalled, `flood_wait`, `not_allowed` for a changed file, `no_session`, and `telegram_error`
  for everything else (cancelled, broker stopped, disk full, too large, Telegram's refusals).

## Packaging and install

The repository is itself the Claude Code plugin and a one-plugin marketplace
(`.claude-plugin/marketplace.json`, plugin source `./`). The plugin declares only the MCP server,
in `.mcp.json`; it runs `uvx --constraints constraints.txt --from ${CLAUDE_PLUGIN_ROOT}
telegram-mcp serve`, so the installed plugin folder is the package source. The plugin ships no
hooks (`tests/test_plugin_manifest.py` fails if one is ever registered for Claude's own tools).
The dialog helper needs `pyobjc-framework-Cocoa`, pinned like every other dependency and
installed on macOS only.

`install.sh` installs with
`claude plugin install telegram-mcp --marketplace maksymskuibida/telegram-mcp#<tag> --scope user`,
which adds the marketplace pinned to the release tag and installs the plugin from that clone.
The tag pinned on the marketplace source is the only version choice: there is no other
version setting to keep in step.

The script reads the state from `claude plugin marketplace list --json` (the marketplace's
`source`, `repo` and `ref`) and `claude plugin list --json` (the plugin's `id`, `scope` and
`installPath`), parsed with `osascript -l JavaScript` so it needs nothing beyond macOS. Same
repository and tag with the plugin present: nothing changes. A marketplace with the same name
from another source: it refuses. Otherwise it installs, then reads the state again and fails
unless the marketplace is at the tag and the plugin is listed.

**Moving to another tag is uninstall, remove the marketplace, install.** `claude plugin update`
never moves a marketplace pinned to a tag, and a marketplace's source cannot be changed in
place, so the script removes the old copy first. If the new install then fails, the old version
is gone; the script says so and prints the command that reinstalls the previous tag.

After installing, it runs `uvx … telegram-mcp --version` once from the plugin folder (at most
120 s), so uv has every package cached before Claude Code's first call; `--version` starts no
background process. A failed warm-up is a warning, never a reason to undo the install.

`--uninstall` uninstalls the plugin and removes the marketplace. It never deletes the data
folder or the Keychain items: logging out first is the person's step, so that Telegram ends
the session too.

Fixed paths and the Keychain service name change only together with a migration step in the
install script.

## What is not here yet

This version has phone and QR-code login, logout, status, the log command and the 32 tools of
the catalogue above, background file transfers, the broker's confirmation dialog, a shared
Telegram connection, idle exit, log rotation and the one-command install script. Folder ids
above 1 from `tg_folders_list` are your custom folders; `tg_chats_list` lists the main list (0)
and the archive (1) by folder. Writes are accepted from Claude Code only. This version is for
trying out, not for daily use.
