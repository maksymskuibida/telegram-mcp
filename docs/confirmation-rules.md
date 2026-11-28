# Confirmation rules

Every action that changes something on your Telegram account, and every marking of messages as
read, runs only after you press **Allow** in the tool's confirmation dialog on your Mac. This
page lists exactly what each dialog says, how long it waits, and what happens when you say no.

The dialog is shown by the background broker itself, inside the tool call, whichever program
made the call. Nothing a program sends to the broker can answer it for you: there is no other
way to confirm a write. Its text is written by the broker alone, from typed fields; a tool can
only supply the values. The same text, with a `[tg-<id>] ` prefix naming the confirmation, is
written to the activity log.

## The kinds of action

Each action belongs to exactly one kind. An action whose kind is not in this table is refused
with `not_allowed` and never asked about.

| Kind | Tools | Dialog title |
|---|---|---|
| send | `tg_messages_send` | Send this message to `<chat>`? |
| file_send | `tg_files_send` | Send this file to `<chat>`? |
| edit | `tg_messages_edit` | Edit your message `<n>` in `<chat>`? |
| delete | `tg_messages_delete` | Delete `<k>` message(s) in `<chat>` for everyone? (or: only for you?) |
| forward | `tg_messages_forward` | Forward `<k>` message(s) from `<source chat>` to `<chat>`? |
| react | `tg_messages_react` | React `<emoji>` to message `<n>` in `<chat>`? |
| pin | `tg_messages_pin` | Pin message `<n>` in `<chat>`? |
| pin | `tg_messages_unpin` | Unpin message `<n>` in `<chat>`? |
| topic_create | `tg_topics_create` | Create the topic «`<title>`» in `<chat>`? |
| chat_create | `tg_chats_create` | Create a new `<basic group, supergroup or channel>` «`<title>`»? |
| join | `tg_chats_join` | Join `<chat>`? (or: Join the chat at `<link>`?) |
| leave | `tg_chats_leave` | Leave `<chat>`? |
| chat_edit | `tg_chats_edit` | Change `<chat>`? |
| invite | `tg_invites_create` | Create an invite link for `<chat>`? |
| admin | `tg_admins_set` | Change the admin rights of «`<name>`» (id `<id>`) in `<chat>`? |
| profile_edit | `tg_profile_edit` | Change your own profile? |
| mark | `tg_chats_mark_read` | Mark `<k>` unread message(s) in `<chat>` as read? |
| mark | `tg_messages_read` with `mark_read` | After reading, mark `<chat>` as read up to the newest message Claude reads (`<k>` unread now)? |

`<chat>` is the chat's name in «», its type and its id, for example
`«Family» (group, id -202)`, so two chats with the same name are told apart. A chat with no
name shows as `a chat with no name (<type>, id <id>)`. Your own chat is named
`your Saved Messages (id <id>)`. A forum topic adds ` in topic «<title>» (id <n>)`.

Names (chats, topics, senders, members, new titles) have line breaks and other control
characters replaced by spaces, « and » replaced by quotes, and are cut to 64 characters, so a
name cannot pose as another chat or as the dialog's own text.

## What the rest of the dialog shows

- **Text is shown as it will be sent.** Line breaks and tabs are kept; every other control
  character, right-to-left override or isolate, and zero-width character is shown as
  `[U+XXXX]`. All text reaches the dialog as data, never as part of a script or command, so
  quotes, backslashes and shell-looking text are shown exactly and run nothing.
- **A long text is cut** after 1,500 characters or 40 lines, with a last line
  `… (N more characters)`. The activity log keeps the whole text.
- **An edit** shows `Now:` with the current text and `New:` with the new text.
- **Delete, forward, react, pin and unpin** list every message they act on, oldest first, as
  `#<id> <sender>, <YYYY-MM-DD HH:MM> UTC:` followed by its text and `[<media>]` when it
  has media. A call that covers several messages starts with a line such as
  `3 messages: #11, #12, #13`, so the cut never hides which ones. At most **20 messages** per
  call; more are refused and Claude is told to split the call. A message id that is not in the
  chat is refused with `not_found`.
- **A forward** names both the chat the messages come from and the chat they go to.
- **Every local file** is shown by its full resolved path, its name and its size.
- **Chat and profile changes** show one line per changed field: `field: before → after`.
- **A new chat** lists its members by name and id, or says `no other members`.
- **An invite link** shows when it expires (or `never`) and its usage limit (or `none`).
- **An admin change** lists all 11 rights (`change_info`, `post_messages`, `edit_messages`,
  `delete_messages`, `ban_users`, `invite_users`, `pin_messages`, `add_admins`, `manage_call`,
  `anonymous`, `manage_topics`) as `on` or `off`, with ` (changes)` after each that differs
  from today. A right the call does not name is off; an unknown right is refused.
- **"N more waiting"** appears while other writes wait behind this one, and updates as they
  arrive or drop out.

A confirmation whose full text would pass **20,000 characters** is refused, not shown; Claude
is told to split the call into smaller ones.

## The buttons and keys

- **Allow** runs this one action, exactly as shown. No key presses it.
- **Deny** is the default button: **Return** presses it. **Escape** and the window's close
  button answer Deny too.
- **Deny all**, shown only while other writes wait, denies this write and every write the
  dialog counted as waiting when you pressed it. A write that arrives after the press gets its
  own dialog.

Claude is told `declined` after a Deny, `declined` with the reason "too many open
confirmations: the person declined all waiting writes" after a Deny all, and `timed_out` when
the dialog was left unanswered.

## One at a time, at most ten

- Dialogs are shown **one at a time**, in the order the calls reached the broker.
- At most **10** confirmations are open at once: the one on screen and nine waiting. An 11th
  write is refused at once, with no dialog, with `too many open confirmations; answer or wait
  for the open ones`. That refusal is not remembered: once a place is free, the same call
  shows a dialog.
- A dialog left unanswered gives up after **120 s**, counted from when it appears.
- A dialog always ends **10 s before** the AI client gives up on the call (Claude Code allows a
  tool call far longer by default; a lower `MCP_TOOL_TIMEOUT` shortens the dialog to that limit
  minus 10 s). Under a client limit of **40 s** every write is refused, with no dialog, by a
  message naming the limit and how to raise it.
- A write still waiting when its caller's limit is 10 s away, or whose caller has gone (the
  client cancelled the call or closed the connection), is dropped: its dialog never appears,
  or the one on screen closes, and the write never runs, even after an Allow. Claude is told
  `timed_out`. A dropped write is not remembered, so the same call shows a dialog again.
- When no dialog can be shown (no logged-in desktop session, for example over SSH, or the
  dialog failed to open), the write is refused with `telegram_error` and the reason. Nothing
  is sent and nothing is remembered.

## Choosing first: deleting and new groups

Two actions have a choice only you can make, so the tool asks for it before the dialog:

- `tg_messages_delete` without `for_everyone`: **Delete these messages only for you or for
  everyone?**, options **Only for you** and **For everyone**.
- `tg_chats_create` with type `group` and no `group_kind`: **Create a basic group or a
  supergroup?**, options **Basic group** and **Supergroup**. (Telegram's apps create a basic
  group, which Telegram upgrades to a supergroup when it grows or needs a supergroup feature.)
  A channel needs no choice.

The tool answers `needs_choice` and prepares nothing; Claude asks you in the chat and calls
again with your pick. Your last pick comes first, marked **(last used)**; with no last pick,
the less far-reaching one comes first (only for you; a basic group). Then the dialog follows
and names the scope: `Delete 1 message(s) in … for everyone?`, `Create a new basic group «…»?`,
`Create a new supergroup «…»?`.

Your last pick of each is kept in `choices.json` in the data folder (mode 0600), holding only
`delete_scope` (`everyone` or `me`) and `group_kind` (`basic` or `supergroup`). It is written
only after an action you allowed has run; a Deny or an unanswered dialog changes nothing. A
missing or damaged file just means there is no last pick.

## What each tool checks before asking

These are refused before any dialog, so you are never asked about something that cannot run:

| Tool | Refused before the dialog |
|---|---|
| `tg_messages_edit` | A message that is not your own (`not_allowed`); text outside 1 to 4,096 characters, or equal to the current text (`invalid_arguments`). |
| `tg_messages_delete`, `tg_messages_forward` | No ids, more than 20, or one named twice (`invalid_arguments`); an id not in the chat (`not_found`). |
| `tg_messages_react` | An emoji longer than 16 characters. |
| `tg_topics_create` | A chat that is not a forum; a title outside 1 to 128 characters. |
| `tg_chats_create` | A type other than `group` or `channel`; a title outside 1 to 128 characters; more than 20 members, a member named twice, yourself as a member, a user the account cannot see, or members for a channel. |
| `tg_chats_join` | Anything other than `@name`, `name`, `t.me/name`, `t.me/+hash` or `t.me/joinchat/hash`; a public chat you are already in; a username that is a person. |
| `tg_chats_leave`, `tg_chats_edit`, `tg_invites_create` | A person's chat or your Saved Messages (only groups and channels). |
| `tg_chats_edit`, `tg_profile_edit` | Nothing to change; a title, name, bio or username outside its limits (bio and description at most 255 characters, a username 5 to 32 letters, digits or underscores, or empty to remove it). |
| `tg_invites_create` | An expiry outside 60 s to one year, a usage limit outside 1 to 99,999. |
| `tg_admins_set` | A chat that is not a supergroup or channel; a right that is not one of the 11. |
| `tg_files_send`, `photo_path` | A file outside the outbox folder, one of the tool's own files, a missing file, a folder or pipe, an empty file, or a file over Telegram's limit (2000 MiB for a send, 10 MB for a photo). |
| every write | Too many sends waiting in the write line, or (for a file send or photo change) 20 transfers already waiting: refused with no dialog; call again later. |

Whether your account may make a change (an admin right, a channel you do not own) is
Telegram's to decide: it refuses after your Allow with `telegram_error`, and nothing is retried.

## What runs after Allow

The call runs exactly what the dialog showed, once: the chat ids, message ids, texts and file
stored with the confirmation, never a new lookup. A title or a message that changed in
Telegram while the dialog was open does not change what is done. A join uses the username or
link you approved. A file send checks the file again and uploads it only if it is the same file
(same device, inode, size and modification time) you were asked about; otherwise nothing is
sent and the tool must ask again.

After your Allow the action enters the write line and must start within 40 s, counted from the
Allow. A file send (or a photo change) shows **one dialog for the call**: after the Allow the
call returns at once with a transfer that uploads the file in the background, with no further
dialog; cancelling a transfer needs no dialog either (a photo change changes its other fields
at once and uploads the photo the same way). Your Allow is used when the action enters the
line: whatever happens to it, it is never run again from that answer. The uploaded parts are
stored where nobody can see them; only one final request, after the last part, sends the file
or sets the photo, and only when the file is still the one you were asked about. So:

- **"Nothing was sent"**: the transfer stopped before that final request (it was cancelled, no
  progress for 60 s, a long flood wait, an error, the broker stopped, the file changed during
  the upload, or the connection for the final request could not be opened). Nobody received
  anything. Sending it needs a new dialog.
- **"The file may or may not have been sent" (`unknown`)**: the final request was made, then
  timed out or lost its connection. It is never made again; look at the chat before asking to
  send it again.

When a chat or profile change also sets a photo, the other fields change at once. If the photo
then cannot start, the error names the fields that were already changed.

If Telegram asks to wait before a change is sent, the change is not sent and the tool says how
long to wait; ask again after that. If the connection drops after a change was sent, the tool
says the outcome is unknown and never sends it twice; look at the chat first.

## One Allow, one call

- One Allow runs **one call**, used at once by the call whose dialog you answered. Calling
  again with the same arguments shows a new dialog.
- The same call made while its dialog is still open is refused, not asked twice.

## Saying no, and asking again

For **60 s** after you press Deny or Deny all, or after a dialog timed out, the same call (same
tool, same arguments) is refused with the same answer (`declined`, the Deny all reason, or
`timed_out`) and no new dialog. This keeps Claude from asking the same thing again and again.

If you tell Claude in the chat to try again, it may call the tool once more with
`ask_again: true`. That only makes the dialog appear again; it never approves anything, and
you answer it like any other. It works at most **twice per action in 10 minutes**; a third time
is refused and Claude is told to ask you in the chat first. A reopened dialog that you never
saw (it was dropped) does not count. After the 60 s a plain call asks again anyway.

These memories live only in the background broker; restarting it forgets them. A logout closes
the dialog on screen and drops every waiting write.

## Marking as read

Reading never marks anything as read: reading messages, listing chats or forum topics,
searching and the lookups behind a dialog all use requests that do not tell Telegram you read
anything. Only two calls mark:

- `tg_chats_mark_read`, and
- `tg_messages_read` with `mark_read: true`.

Inside the call, the broker first checks how many messages are unread:

- **Nothing unread:** it runs with no dialog and marks nothing.
- **Something unread:** one dialog names the chat and the count. With Allow, messages are
  marked only up to the newest one counted at that moment; a message that arrives while the
  dialog is open, or later, stays unread. `tg_messages_read` marks no further than the newest
  message it returned either. Telegram marks everything up to one message, so older unread
  messages are marked too; the dialog says so.
- **The check fails:** nothing is marked and the tool says why.

In a forum group, a mark must name one topic with `topic_id`; `tg_topics_list` lists them and
marks nothing. Unread mentions and reactions are cleared only together with the messages they
belong to.

When you decline marking for `tg_messages_read`, do not answer, or no dialog can be shown, the
messages are still returned, with `marked: false` and a note saying why. In a client other than
Claude Code, `mark_read` is ignored and the read runs.

## The activity log

Every confirmation (its full text), every decision (`allowed`, `declined`, `declined_all`,
`timed_out`, `dropped`, `unavailable`), every repeat refusal and every `ask_again` is written to
the activity log. A confirmation that cannot be written to the log is never shown. The session
and `api_hash` are replaced with `[redacted]`, and the secret part of an invite link (after
`t.me/+` or `joinchat/`) with `…` (the dialog itself shows you the whole link).
