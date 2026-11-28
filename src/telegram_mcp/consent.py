"""The ConsentGate: which actions need the person's confirmation, the approvals that carry it,
and the remembered Denies and timeouts (C2; rules BR3.1 to BR3.9, BR10, BR12, BR13.2,
BR13.6, BR13.8; FR1.5, FR1.6.2 to FR1.6.4, FR2.1).

An approval is prepared by ``check`` (or ``mark_check``) from the fields a tool's describer
filled. The broker then shows its own dialog and tells the gate what the person did: an Allow
``confirm``s the approval, which the same call ``consume``s at once; a Deny, a Deny all or a
dialog left unanswered ``decline``s it; a write dropped from the dialog queue (its caller left
or ran out of time) is ``withdraw``n. Nothing a socket client sends can confirm an approval.

A Deny, a Deny all or a timeout is remembered for 60 s so that the same call is told why
instead of asked again, unless the person asked in the chat to try again (``ask_again``). At
most ten approvals are open at once. Everything lives in memory only, so a restart forgets
it."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Literal

from telegram_mcp.gateway.models import SAVED_MESSAGES, ChatRef
from telegram_mcp.prompts import (
    KINDS,
    MARK,
    NOT_ALLOWED_MESSAGE,
    PromptError,
    PromptFields,
    render_question,
    sanitize_chat_name,
)

__all__ = ["sanitize_chat_name"]

OUTCOME_MEMORY = timedelta(seconds=60)
ASK_AGAIN_WINDOW = timedelta(minutes=10)
ASK_AGAIN_LIMIT = 2
MAX_OPEN_APPROVALS = 10
"""FR1.6.3: the dialog on screen plus nine waiting."""
MAX_RECENT_OUTCOMES = 100
_ID_LENGTH = 10
TOO_MANY_MESSAGE = "too many open confirmations; answer or wait for the open ones"
ALREADY_ASKING_MESSAGE = (
    "The person is already being asked about this same action; wait for that answer."
)
NOT_FOUND_TOOL_MESSAGE = "This version has no tool with that name."
DECLINED_MESSAGE = (
    "The person declined this action. Do not try it again unless the person asks you to in "
    "the chat; then call it again with ask_again set to true."
)
DECLINED_ALL_MESSAGE = "too many open confirmations: the person declined all waiting writes"
TIMED_OUT_MESSAGE = (
    "The person did not answer in time. Do not try it again unless the person asks you to in "
    "the chat; then call it again with ask_again set to true."
)
ASKED_TOO_OFTEN_MESSAGE = (
    "The person has declined this action several times; ask them in the chat before trying "
    "again later."
)

Outcome = Literal["declined", "declined_all", "timed_out"]

OUTCOME_MESSAGES: dict[Outcome, str] = {
    "declined": DECLINED_MESSAGE,
    "declined_all": DECLINED_ALL_MESSAGE,
    "timed_out": TIMED_OUT_MESSAGE,
}
OUTCOME_CODES: dict[Outcome, str] = {
    "declined": "declined",
    "declined_all": "declined",  # a Deny all is a Deny for every call it covered (FR1.6.2)
    "timed_out": "timed_out",
}


class ActionKind(StrEnum):
    READ = "read"
    WRITE = "write"
    MARK = "mark"


@dataclass(frozen=True)
class ActionDecl:
    tool: str
    kind: ActionKind
    write_kind: str | None = None
    marks_read_option: bool = False


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    DECLINED = "declined"
    EXPIRED = "expired"
    USED = "used"


@dataclass
class PendingApproval:
    """A prepared confirmation and its decision. The Telegram call runs against ``prompt`` and
    the send fields copied from it, never against values resolved again (BR3.9). ``question``
    is the full text logged as the prompt entry; the dialog shows the same fields."""

    id: str
    tool: str
    args_digest: str
    write_kind: str
    prompt: PromptFields
    question: str
    option_descriptions: tuple[str, str]
    created_at: datetime
    chat_id: int | None = None
    chat_name: str = ""
    chat_type: str = ""
    content: str = ""
    reply_to: int | None = None
    topic_id: int | None = None
    mark_upto: int | None = None
    status: ApprovalStatus = ApprovalStatus.PENDING
    answered_at: datetime | None = None
    reopened: bool = False
    """Prepared after an ask_again; withdrawing it gives that reopening back (FR1.6.4)."""


@dataclass
class RecentOutcome:
    """The remembered Deny, Deny all or timeout of one digest (BR12.4 to BR12.6). ``outcome``
    is None once ``until`` has passed while the ask_again window is still counted."""

    args_digest: str
    outcome: Outcome | None
    approval_id: str
    until: datetime
    asks_again: int = 0
    asks_again_window_start: datetime | None = None
    reopen_pending: bool = False
    """An ask_again cleared the outcome and the next approval for this digest is its dialog."""


GateEventKind = Literal["ask_again", "ask_again_refused", "ask_again_unneeded"]


@dataclass(frozen=True)
class GateEvent:
    """Something the broker logs: every ask_again, honoured or not (BR12.5, BR15.1)."""

    kind: GateEventKind
    tool: str
    args_digest: str
    approval_id: str | None = None
    code: str | None = None


@dataclass(frozen=True)
class Allow:
    pass


@dataclass(frozen=True)
class Ask:
    approval: PendingApproval


@dataclass(frozen=True)
class Refuse:
    code: str
    message: str


Decision = Allow | Ask | Refuse


class DigestError(ValueError):
    """The arguments cannot be hashed canonically (they hold a float)."""


def canonical_digest(tool: str, args: Mapping[str, Any]) -> str:
    """sha256 of the UTF-8 JSON of {"tool", "args"} with sorted keys and no whitespace (C1).

    ``args`` must already be validated with every default filled and ``ask_again`` removed."""
    _refuse_floats(args)
    payload = json.dumps(
        {"tool": tool, "args": args}, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _refuse_floats(value: object) -> None:
    if isinstance(value, float):
        raise DigestError("floats cannot be part of a confirmed action")
    if isinstance(value, Mapping):
        for item in value.values():
            _refuse_floats(item)
    elif isinstance(value, list | tuple):
        for item in value:
            _refuse_floats(item)


def _new_id() -> str:
    return base64.b32encode(secrets.token_bytes(10)).decode("ascii").lower()[:_ID_LENGTH]


def remembered_refusal(outcome: Outcome) -> Refuse:
    """What a call is told while its Deny, Deny all or timeout is remembered."""
    return Refuse(OUTCOME_CODES[outcome], OUTCOME_MESSAGES[outcome])


@dataclass
class _Store:
    approvals: dict[str, PendingApproval] = field(default_factory=dict)
    outcomes: dict[str, RecentOutcome] = field(default_factory=dict)
    events: list[GateEvent] = field(default_factory=list)


class ConsentGate:
    def __init__(self, decls: Mapping[str, ActionDecl], *, clock: Callable[[], datetime]) -> None:
        self._decls = dict(decls)
        self._clock = clock
        self._store = _Store()

    # Kinds -----------------------------------------------------------------------------------

    def kind_of(self, tool: str) -> ActionKind:
        """The declared kind; a tool with no declaration is a write (BR3.1)."""
        decl = self._decls.get(tool)
        return decl.kind if decl is not None else ActionKind.WRITE

    def effective_kind(self, tool: str, args: Mapping[str, Any]) -> ActionKind:
        """Mark for the mark tool, and for the read tool asked to mark (BR10.2)."""
        decl = self._decls.get(tool)
        if decl is None:
            return ActionKind.WRITE
        if decl.marks_read_option and args.get("mark_read") is True:
            return ActionKind.MARK
        return decl.kind

    def row_refusal(self, tool: str) -> Refuse | None:
        """The refusal for a write or mark with no kind table row, or None (BR10.1)."""
        row = self._kind_row(tool)
        return row if isinstance(row, Refuse) else None

    def _kind_row(self, tool: str) -> str | Refuse:
        """The kind table row a write or mark runs through; none refuses (BR10.1)."""
        decl = self._decls.get(tool)
        if decl is None:
            return Refuse("not_found", NOT_FOUND_TOOL_MESSAGE)
        if decl.kind is ActionKind.MARK or decl.marks_read_option:
            return MARK
        if decl.write_kind is None or decl.write_kind not in KINDS or decl.write_kind == MARK:
            return Refuse("not_allowed", NOT_ALLOWED_MESSAGE)
        return decl.write_kind

    # Deciding ----------------------------------------------------------------------------------

    def open_count(self) -> int:
        return sum(1 for a in self._store.approvals.values() if _is_open(a))

    def remembered_count(self) -> int:
        return len(self._store.outcomes)

    def lookup(self, tool: str, digest: str, *, ask_again: bool = False) -> Decision | None:
        """What answers this call before any dialog is built: a read is allowed; the same call
        already waiting for the person, a remembered Deny or timeout, or a full set of open
        confirmations refuses. None means a new confirmation is needed (W1 step 4).

        The cap is checked before ``ask_again`` is counted, so a refusal for being full never
        uses up a reopening and is never remembered (FR1.6.3)."""
        if self.kind_of(tool) is ActionKind.READ and not self._marks(tool):
            return Allow()
        row = self._kind_row(tool)
        if isinstance(row, Refuse):
            return row
        for approval in self._store.approvals.values():
            if approval.tool == tool and approval.args_digest == digest and _is_open(approval):
                self._note_unneeded(ask_again, tool, digest)
                return Refuse("telegram_error", ALREADY_ASKING_MESSAGE)
        remembered = self._live_outcome(digest)
        if not ask_again and remembered is not None and remembered.outcome is not None:
            return remembered_refusal(remembered.outcome)
        if self.open_count() >= MAX_OPEN_APPROVALS:
            return Refuse("telegram_error", TOO_MANY_MESSAGE)
        if ask_again:
            return self._ask_again(tool, digest, remembered)
        return None

    def _marks(self, tool: str) -> bool:
        decl = self._decls.get(tool)
        return decl is not None and decl.marks_read_option

    def check(
        self,
        tool: str,
        digest: str,
        fields: PromptFields,
        *,
        ask_again: bool = False,
        mark_upto: int | None = None,
    ) -> Decision:
        """Allow, ask or refuse; a new approval is prepared from ``fields`` only when nothing
        answers first (BR3.2, BR11, BR12.4, BR12.5, FR1.6.3)."""
        found = self.lookup(tool, digest, ask_again=ask_again)
        if found is not None:
            return found
        row = self._kind_row(tool)
        if isinstance(row, Refuse):  # lookup refuses this first; kept for the type
            return row
        if fields.action != row:
            return Refuse("not_allowed", NOT_ALLOWED_MESSAGE)
        try:
            return Ask(self._prepare(tool, digest, row, fields, mark_upto))
        except PromptError as error:
            return Refuse(error.code, error.message)

    def mark_check(
        self,
        tool: str,
        digest: str,
        fields: PromptFields,
        newest_id: int,
        *,
        ask_again: bool = False,
    ) -> Decision:
        """A mark with nothing unread runs with no dialog; otherwise one dialog names the chat
        and the count, and the approval marks only up to ``newest_id`` (BR13.2, BR13.3)."""
        if not fields.unread:
            return Allow()
        return self.check(tool, digest, fields, ask_again=ask_again, mark_upto=newest_id)

    def _prepare(
        self,
        tool: str,
        digest: str,
        kind: str,
        fields: PromptFields,
        mark_upto: int | None,
    ) -> PendingApproval:
        approval_id = _new_id()
        while approval_id in self._store.approvals:
            approval_id = _new_id()
        now = self._clock()
        question, descriptions = render_question(approval_id, fields, now=now)
        chat = fields.chat
        approval = PendingApproval(
            id=approval_id,
            tool=tool,
            args_digest=digest,
            write_kind=kind,
            prompt=fields,
            question=question,
            option_descriptions=descriptions,
            created_at=now,
            chat_id=chat.id if chat is not None else None,
            chat_name=_chat_name(chat),
            chat_type=chat.type if chat is not None else "",
            content=fields.content,
            reply_to=fields.details.message_id if kind == "send" else None,
            topic_id=fields.topic.topic_id if fields.topic is not None else None,
            mark_upto=mark_upto,
        )
        remembered = self._store.outcomes.get(digest)
        if remembered is not None and remembered.reopen_pending:
            remembered.reopen_pending = False
            approval.reopened = True
        self._store.approvals[approval_id] = approval
        return approval

    # The person's answer, from the broker's dialog only (FR1.4, FR1.5, FR2.1) -----------------

    def confirm(self, approval_id: str) -> PendingApproval | None:
        """The person pressed Allow in this approval's dialog. Only a pending approval is
        confirmed; the same call then uses it at once with ``consume``."""
        approval = self._pending(approval_id)
        if approval is None:
            return None
        approval.status = ApprovalStatus.CONFIRMED
        approval.answered_at = self._clock()
        return approval

    def decline(self, approval_id: str, outcome: Outcome) -> PendingApproval | None:
        """The person pressed Deny or Deny all, closed the dialog, or left it unanswered. The
        outcome is remembered for 60 s against the call's digest (FR1.5, FR1.6.2)."""
        approval = self._pending(approval_id)
        if approval is None:
            return None
        now = self._clock()
        approval.answered_at = now
        approval.status = (
            ApprovalStatus.EXPIRED if outcome == "timed_out" else ApprovalStatus.DECLINED
        )
        self._remember(approval, outcome, now)
        return approval

    def withdraw(self, approval_id: str) -> None:
        """Forget an approval whose dialog was never answered by the person: its prompt could
        not be logged (BR15.1), its caller left or ran out of time, or the dialog could not be
        shown (FR1.6.4, FR1.7). Nothing is remembered, and an ask_again that reopened this
        call is given back, since the person never answered it."""
        approval = self._store.approvals.pop(approval_id, None)
        if approval is None or not approval.reopened:
            return
        remembered = self._store.outcomes.get(approval.args_digest)
        if remembered is not None and remembered.asks_again > 0:
            remembered.asks_again -= 1

    def _pending(self, approval_id: str) -> PendingApproval | None:
        approval = self._store.approvals.get(approval_id)
        if approval is None or approval.status is not ApprovalStatus.PENDING:
            return None
        return approval

    def consume(self, tool: str, digest: str) -> PendingApproval | None:
        """Use the one confirmed approval with this tool and digest; it can never be used
        again (BR3.6, BR12.2). None means the action has no Allow."""
        for approval in self._store.approvals.values():
            if (
                approval.tool == tool
                and approval.args_digest == digest
                and approval.status is ApprovalStatus.CONFIRMED
            ):
                approval.status = ApprovalStatus.USED
                return approval
        return None

    # ask_again and remembered outcomes ----------------------------------------------------------

    def _note_unneeded(self, ask_again: bool, tool: str, digest: str) -> None:
        if ask_again:
            self._store.events.append(GateEvent("ask_again_unneeded", tool, digest))

    def _ask_again(
        self, tool: str, digest: str, remembered: RecentOutcome | None
    ) -> Decision | None:
        """BR12.5: drop a remembered outcome so a new dialog is shown, at most twice per digest
        in 10 minutes. It never confirms, extends or reuses an approval."""
        if remembered is None or remembered.outcome is None:
            approval_id = remembered.approval_id if remembered is not None else None
            self._store.events.append(
                GateEvent("ask_again_unneeded", tool, digest, approval_id=approval_id)
            )
            return None
        now = self._clock()
        start = remembered.asks_again_window_start
        if start is None or now - start > ASK_AGAIN_WINDOW:
            remembered.asks_again, remembered.asks_again_window_start = 0, now
        code = OUTCOME_CODES[remembered.outcome]
        if remembered.asks_again >= ASK_AGAIN_LIMIT:
            self._store.events.append(
                GateEvent(
                    "ask_again_refused",
                    tool,
                    digest,
                    approval_id=remembered.approval_id,
                    code=code,
                )
            )
            return Refuse(code, ASKED_TOO_OFTEN_MESSAGE)
        remembered.asks_again += 1
        remembered.outcome = None
        remembered.reopen_pending = True
        self._store.events.append(
            GateEvent("ask_again", tool, digest, approval_id=remembered.approval_id)
        )
        return None

    def recent_outcome(self, digest: str) -> RecentOutcome | None:
        """The remembered Deny, Deny all or timeout for this digest while it still applies
        (BR12.4)."""
        remembered = self._live_outcome(digest)
        if remembered is None or remembered.outcome is None:
            return None
        return remembered

    def _live_outcome(self, digest: str) -> RecentOutcome | None:
        remembered = self._store.outcomes.get(digest)
        if (
            remembered is not None
            and remembered.outcome is not None
            and self._clock() > remembered.until
        ):
            remembered.outcome = None
        return remembered

    def _remember(self, approval: PendingApproval, outcome: Outcome, moment: datetime) -> None:
        outcomes = self._store.outcomes
        previous = outcomes.pop(approval.args_digest, None)
        outcomes[approval.args_digest] = RecentOutcome(
            args_digest=approval.args_digest,
            outcome=outcome,
            approval_id=approval.id,
            until=moment + OUTCOME_MEMORY,
            asks_again=previous.asks_again if previous is not None else 0,
            asks_again_window_start=(
                previous.asks_again_window_start if previous is not None else None
            ),
        )
        while len(outcomes) > MAX_RECENT_OUTCOMES:
            del outcomes[next(iter(outcomes))]

    def drain_events(self) -> list[GateEvent]:
        events, self._store.events = self._store.events, []
        return events

    # Cleaning up ----------------------------------------------------------------------------

    def sweep(self) -> None:
        """Forget answered and used approvals, and remembered outcomes whose 60 s and ask_again
        window are both over (BR12.6). An open approval is kept: its dialog decides."""
        self._store.approvals = {k: a for k, a in self._store.approvals.items() if _is_open(a)}
        now = self._clock()
        for digest in list(self._store.outcomes):
            remembered = self._live_outcome(digest)
            if remembered is None or remembered.outcome is not None:
                continue
            start = remembered.asks_again_window_start
            if start is None or now - start > ASK_AGAIN_WINDOW:
                del self._store.outcomes[digest]

    def drop_open(self) -> list[PendingApproval]:
        """Withdraw every open approval now (logout): none can be confirmed or used any more,
        and none is remembered. They are returned."""
        dropped = [a for a in self._store.approvals.values() if _is_open(a)]
        for approval in dropped:
            approval.status = ApprovalStatus.EXPIRED
            self._store.approvals.pop(approval.id, None)
        return dropped


def _chat_name(chat: ChatRef | None) -> str:
    if chat is None:
        return ""
    return SAVED_MESSAGES if chat.saved_messages else chat.name


def _is_open(approval: PendingApproval) -> bool:
    return approval.status in (ApprovalStatus.PENDING, ApprovalStatus.CONFIRMED)
