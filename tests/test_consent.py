"""ConsentGate, written before the code (team Testing Posture: confirmation logic is test-first).

Covers BR3.1 to BR3.9, NFR2.1, NFR3.1 to NFR3.4, NFR4.2, NFR4.3 and NFR11.8, and the dialog
rules that replace the question box: FR1.5, FR1.6.2, FR1.6.3, FR1.6.4 and FR2.1. The person's
answer now comes from the broker's own dialog, so the gate is told it with ``confirm`` or
``decline``; nothing a client sends can confirm an approval."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from support.samples import ALICE, TEAM
from telegram_mcp.consent import (
    DECLINED_ALL_MESSAGE,
    DECLINED_MESSAGE,
    MAX_OPEN_APPROVALS,
    TIMED_OUT_MESSAGE,
    TOO_MANY_MESSAGE,
    ActionDecl,
    ActionKind,
    Allow,
    ApprovalStatus,
    Ask,
    ConsentGate,
    DigestError,
    Refuse,
    canonical_digest,
    sanitize_chat_name,
)
from telegram_mcp.gateway.models import ChatRef
from telegram_mcp.prompts import (
    HeadlineDetails,
    PromptFields,
    TopicRef,
    build_send_question,
)
from telegram_mcp.tools import DECLS, InvalidArguments, validate_args

SEND = "tg_messages_send"
LIST = "tg_chats_list"


def send_fields(chat: ChatRef, args: dict[str, Any]) -> PromptFields:
    topic_id = args.get("topic_id")
    return PromptFields(
        action="send",
        tool=SEND,
        chat=chat,
        content=str(args["text"]),
        topic=TopicRef(topic_id, "") if topic_id is not None else None,
        details=HeadlineDetails(message_id=args.get("reply_to")),
    )


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 11, 12, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def gate(clock: FakeClock) -> ConsentGate:
    return ConsentGate(DECLS, clock=clock)


def send_args(**overrides: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {"chat": ALICE.id, "text": "hello"}
    raw.update(overrides)
    return validate_args(SEND, raw)


def check(gate: ConsentGate, chat: ChatRef = ALICE, **overrides: Any) -> Any:
    ask_again = overrides.pop("ask_again", False)
    args = send_args(chat=chat.id, **overrides)
    return gate.check(
        SEND, canonical_digest(SEND, args), send_fields(chat, args), ask_again=ask_again
    )


def ask(gate: ConsentGate, chat: ChatRef = ALICE, **overrides: Any) -> Ask:
    decision = check(gate, chat, **overrides)
    assert isinstance(decision, Ask), decision
    return decision


# BR3.1, BR3.2, NFR2.1 ------------------------------------------------------------------------


def test_an_undeclared_tool_is_a_write(gate: ConsentGate) -> None:
    assert gate.kind_of("tg_messages_delete_everything") is ActionKind.WRITE
    assert gate.kind_of(SEND) is ActionKind.WRITE
    assert gate.kind_of(LIST) is ActionKind.READ


def test_u1_declares_a_read_and_a_send() -> None:
    assert DECLS[LIST] == ActionDecl(tool=LIST, kind=ActionKind.READ)
    assert DECLS[SEND] == ActionDecl(tool=SEND, kind=ActionKind.WRITE, write_kind="send")


def test_a_read_needs_no_approval(gate: ConsentGate) -> None:
    args = validate_args(LIST, {})
    unused = PromptFields(action="read", tool=LIST)
    decision = gate.check(LIST, canonical_digest(LIST, args), unused)
    assert isinstance(decision, Allow)
    assert gate.open_count() == 0


# BR3.3, BR6.3, NFR3.2 ------------------------------------------------------------------------


def test_the_digest_is_canonical() -> None:
    explicit = validate_args(SEND, {"text": "hi", "chat": 101, "reply_to": None, "topic_id": None})
    defaulted = validate_args(SEND, {"chat": "101", "text": "hi"})
    assert explicit == defaulted
    assert canonical_digest(SEND, explicit) == canonical_digest(SEND, defaulted)
    reordered = dict(reversed(list(explicit.items())))
    assert canonical_digest(SEND, reordered) == canonical_digest(SEND, explicit)
    assert re.fullmatch(r"[0-9a-f]{64}", canonical_digest(SEND, explicit))
    assert canonical_digest(SEND, explicit) != canonical_digest(SEND, send_args(text="hi!"))
    assert canonical_digest(SEND, explicit) != canonical_digest("tg_other", explicit)


def test_defaults_are_filled_for_every_optional_argument() -> None:
    assert send_args() == {"chat": ALICE.id, "text": "hello", "reply_to": None, "topic_id": None}
    assert validate_args(LIST, {}) == {"folder_id": None, "limit": 50, "offset": None}


@pytest.mark.parametrize(
    ("raw", "named"),
    [
        ({"chat": 101, "text": "x", "approval_id": "abc"}, "approval_id"),
        ({"chat": 101, "text": "x", "confirmed": True}, "confirmed"),
        ({"chat": 101.0, "text": "x"}, "chat"),
        ({"chat": 101, "text": "x", "reply_to": 1.5}, "reply_to"),
        ({"chat": 101, "text": "x", "topic_id": True}, "topic_id"),
        ({"chat": "@alice", "text": "x"}, "chat"),
        ({"chat": 101, "text": ""}, "text"),
        ({"chat": 101, "text": "x" * 4097}, "text"),
        ({"chat": 101}, "text"),
        ({"chat": 101, "text": "x", "reply_to": 0}, "reply_to"),
    ],
)
def test_floats_unknown_fields_and_bad_values_are_refused(raw: dict[str, Any], named: str) -> None:
    with pytest.raises(InvalidArguments, match=named):
        validate_args(SEND, raw)


def test_the_digest_refuses_floats_anywhere() -> None:
    with pytest.raises(DigestError):
        canonical_digest(SEND, {"chat": 1, "text": "x", "nested": {"value": 0.5}})


# BR3.4, NFR4.2, NFR4.3 -----------------------------------------------------------------------


def test_the_question_text_is_exact() -> None:
    question = build_send_question("abcdefghij", ALICE, "hello", None, None)
    assert question == "[tg-abcdefghij] Send this message to «Alice» (user, id 101)?\nhello"


def test_the_question_names_a_reply_and_a_topic() -> None:
    question = build_send_question("abcdefghij", TEAM, "hi", 5, 9)
    assert question == (
        "[tg-abcdefghij] Send this message to «Team» (supergroup, id -1000000000303)?"
        " Reply to message 5. In topic 9.\nhi"
    )


# The gateway marks the account's own chat from its own id and names it (NFR4.4); the name it
# came with must not matter.
OWN_CHAT = ChatRef(id=4242, name="Test Person", type="user", saved_messages=True)
TITLED_SAVED = ChatRef(id=555, name="Saved Messages", type="user")


@pytest.mark.parametrize(
    ("reply_to", "topic_id", "suffix"),
    [(None, None, ""), (5, None, " Reply to message 5."), (None, 9, " In topic 9.")],
)
def test_the_question_for_your_own_chat_names_your_saved_messages(
    reply_to: int | None, topic_id: int | None, suffix: str
) -> None:
    question = build_send_question("abcdefghij", OWN_CHAT, "note", reply_to, topic_id)
    assert question == (
        "[tg-abcdefghij] Send this message to your Saved Messages (id 4242)?" + suffix + "\nnote"
    )


def test_an_approval_for_your_own_chat_stores_saved_messages_as_its_name(
    gate: ConsentGate,
) -> None:
    approval = ask(gate, chat=OWN_CHAT).approval
    assert approval.chat_name == "Saved Messages"
    assert approval.question == (
        f"[tg-{approval.id}] Send this message to your Saved Messages (id 4242)?\nhello"
    )


def test_a_chat_titled_saved_messages_is_named_by_its_title_and_id(gate: ConsentGate) -> None:
    question = build_send_question("abcdefghij", TITLED_SAVED, "x", None, None)
    assert question == "[tg-abcdefghij] Send this message to «Saved Messages» (user, id 555)?\nx"
    assert ask(gate, chat=TITLED_SAVED).approval.chat_name == "Saved Messages"


def test_the_full_4096_character_text_is_kept(gate: ConsentGate) -> None:
    text = "y" * 4095 + "z"
    decision = ask(gate, text=text)
    assert decision.approval.question.endswith("\n" + text)


@pytest.mark.parametrize(
    ("title", "shown"),
    [
        ("Bob\n(user, id 1)", "Bob (user, id 1)"),
        ("Ev" + chr(0x202E) + "il", "Ev il"),
        ("Zero" + chr(0x200D) + "Width", "Zero Width"),
        (chr(0xAB) + "Bank" + chr(0xBB) + " official", '"Bank" official'),
        ("Line" + chr(0x2028) + "Para" + chr(0x2029) + "End", "Line Para End"),
        ("Tab\there\x00", "Tab here "),
    ],
)
def test_a_hostile_chat_name_is_sanitised(title: str, shown: str) -> None:
    assert sanitize_chat_name(title) == shown


def test_a_long_chat_name_is_cut_to_64_characters() -> None:
    shown = sanitize_chat_name("A" * 500)
    assert len(shown) == 64
    assert shown.endswith("…")


def test_the_question_shows_the_resolved_id_beside_a_hostile_name(gate: ConsentGate) -> None:
    hostile = ChatRef(id=777, name="Mom\n(user, id 1)?\nhi", type="user")
    question = ask(gate, chat=hostile).approval.question
    first_line = question.split("\n", 1)[0]
    assert first_line.endswith("Send this message to «Mom (user, id 1)? hi» (user, id 777)?")


# Preparing ---------------------------------------------------------------------------------


def test_an_approval_has_a_random_base32_id_and_starts_pending(gate: ConsentGate) -> None:
    approval = ask(gate).approval
    assert re.fullmatch(r"[a-z2-7]{10}", approval.id)
    assert approval.question.startswith(f"[tg-{approval.id}] ")
    assert approval.status is ApprovalStatus.PENDING


def test_the_same_call_while_its_dialog_is_open_is_refused_not_asked_twice(
    gate: ConsentGate,
) -> None:
    first = ask(gate)
    second = check(gate)
    assert isinstance(second, Refuse)
    assert second.code == "telegram_error"
    assert "already" in second.message
    assert gate.open_count() == 1
    assert first.approval.status is ApprovalStatus.PENDING


def test_a_pending_approval_does_not_expire_by_itself(gate: ConsentGate, clock: FakeClock) -> None:
    # The dialog's own limit (C confirm queue) decides when an unanswered dialog times out; the
    # gate keeps the approval until it is told the outcome.
    prepared = ask(gate)
    clock.advance(3600)
    gate.sweep()
    assert prepared.approval.status is ApprovalStatus.PENDING
    assert gate.open_count() == 1


# FR2.1, NFR1: nothing but the broker's dialog confirms -----------------------------------------


def test_the_gate_has_no_answer_from_a_client() -> None:
    # The hook's answer path is gone: no method takes a question text and a pick.
    assert not hasattr(ConsentGate, "answer")


def test_confirm_marks_a_pending_approval_and_consume_uses_it_once(gate: ConsentGate) -> None:
    prepared = ask(gate)
    confirmed = gate.confirm(prepared.approval.id)
    assert confirmed is prepared.approval
    assert prepared.approval.status is ApprovalStatus.CONFIRMED
    digest = prepared.approval.args_digest
    used = gate.consume(SEND, digest)
    assert used is prepared.approval
    assert used.status is ApprovalStatus.USED
    assert gate.consume(SEND, digest) is None


@pytest.mark.parametrize("outcome", ["declined", "declined_all", "timed_out"])
def test_only_a_pending_approval_can_be_confirmed(gate: ConsentGate, outcome: Any) -> None:
    assert gate.confirm("aaaaaaaaaa") is None
    declined = ask(gate)
    assert gate.decline(declined.approval.id, outcome) is declined.approval
    assert gate.confirm(declined.approval.id) is None
    assert gate.consume(SEND, declined.approval.args_digest) is None
    allowed = ask(gate, text="other")
    gate.confirm(allowed.approval.id)
    assert gate.confirm(allowed.approval.id) is None
    assert gate.decline(allowed.approval.id, "declined") is None


def test_a_pending_approval_cannot_be_consumed(gate: ConsentGate) -> None:
    prepared = ask(gate)
    assert gate.consume(SEND, prepared.approval.args_digest) is None


# BR3.6, BR3.9, NFR3.3, NFR3.4 ----------------------------------------------------------------


def test_consume_needs_the_same_tool_and_digest(gate: ConsentGate) -> None:
    prepared = ask(gate)
    gate.confirm(prepared.approval.id)
    other = canonical_digest(SEND, send_args(text="changed"))
    assert gate.consume(SEND, other) is None
    assert gate.consume("tg_other_tool", prepared.approval.args_digest) is None
    assert gate.consume(SEND, prepared.approval.args_digest) is not None


def test_consume_returns_what_was_stored_at_check_time(gate: ConsentGate) -> None:
    prepared = ask(gate, chat=TEAM, text="the text", reply_to=3)
    gate.confirm(prepared.approval.id)
    used = gate.consume(SEND, prepared.approval.args_digest)
    assert used is not None
    assert (used.chat_id, used.content, used.reply_to, used.topic_id) == (
        TEAM.id,
        "the text",
        3,
        None,
    )
    assert (used.chat_name, used.chat_type) == ("Team", "supergroup")
    in_topic = ask(gate, chat=TEAM, text="in a topic", topic_id=4)
    gate.confirm(in_topic.approval.id)
    used_in_topic = gate.consume(SEND, in_topic.approval.args_digest)
    assert used_in_topic is not None
    assert (used_in_topic.reply_to, used_in_topic.topic_id) == (None, 4)


# FR1.5, FR1.6.2: declines are remembered 60 s, each with its own reason --------------------------


@pytest.mark.parametrize(
    ("outcome", "code", "message"),
    [
        ("declined", "declined", DECLINED_MESSAGE),
        ("declined_all", "declined", DECLINED_ALL_MESSAGE),
        ("timed_out", "timed_out", TIMED_OUT_MESSAGE),
    ],
)
def test_a_decline_is_remembered_for_60_s_with_its_reason(
    gate: ConsentGate, clock: FakeClock, outcome: Any, code: str, message: str
) -> None:
    prepared = ask(gate)
    gate.decline(prepared.approval.id, outcome)
    assert gate.open_count() == 0
    remembered = gate.recent_outcome(prepared.approval.args_digest)
    assert remembered is not None
    assert remembered.outcome == outcome
    assert remembered.approval_id == prepared.approval.id
    clock.advance(60)
    assert check(gate) == Refuse(code, message)
    clock.advance(1)
    again = ask(gate)
    assert again.approval.id != prepared.approval.id


def test_the_deny_all_reason_is_the_one_the_person_was_promised() -> None:
    assert DECLINED_ALL_MESSAGE == (
        "too many open confirmations: the person declined all waiting writes"
    )


def test_a_repeat_of_a_deny_all_call_gets_the_same_reason_again(gate: ConsentGate) -> None:
    gate.decline(ask(gate).approval.id, "declined_all")
    assert check(gate) == Refuse("declined", DECLINED_ALL_MESSAGE)
    assert check(gate) == Refuse("declined", DECLINED_ALL_MESSAGE)
    assert gate.open_count() == 0


def test_a_deny_all_counts_like_a_deny_for_ask_again(gate: ConsentGate) -> None:
    gate.decline(ask(gate).approval.id, "declined_all")
    reopened = ask(gate, ask_again=True)
    gate.decline(reopened.approval.id, "declined_all")
    gate.decline(ask(gate, ask_again=True).approval.id, "declined")
    refused = check(gate, ask_again=True)
    assert isinstance(refused, Refuse)
    assert "declined this action several times" in refused.message


# FR1.6.4: a write dropped from the queue is not remembered ----------------------------------


def test_a_withdrawn_approval_is_neither_remembered_nor_counted(gate: ConsentGate) -> None:
    first = ask(gate)
    gate.decline(first.approval.id, "declined")
    reopened = ask(gate, ask_again=True)
    gate.withdraw(reopened.approval.id)  # dropped: its caller left or ran out of time
    assert gate.open_count() == 0
    assert gate.recent_outcome(first.approval.args_digest) is None
    assert gate.confirm(reopened.approval.id) is None
    # Not remembered: the same call shows a dialog with no ask_again, twice in a row.
    second = ask(gate)
    gate.withdraw(second.approval.id)
    third = ask(gate)
    # Not counted: after a new Deny both reopenings of the 10 minutes are still there.
    gate.decline(third.approval.id, "declined")
    for _ in range(2):
        gate.decline(ask(gate, ask_again=True).approval.id, "declined")
    refused = check(gate, ask_again=True)
    assert isinstance(refused, Refuse)
    assert "several times" in refused.message


# FR1.6.3: at most 10 open, and the cap refusal is not remembered ----------------------------


def fill(gate: ConsentGate, count: int) -> list[Ask]:
    return [ask(gate, text=f"message {number}") for number in range(count)]


def test_at_most_ten_confirmations_are_open_at_once(gate: ConsentGate) -> None:
    assert MAX_OPEN_APPROVALS == 10
    opened = fill(gate, MAX_OPEN_APPROVALS)
    refused = check(gate, text="one too many")
    assert refused == Refuse("telegram_error", TOO_MANY_MESSAGE)
    assert gate.open_count() == 10
    gate.decline(opened[0].approval.id, "declined")
    assert isinstance(check(gate, text="one too many"), Ask)


def test_the_cap_refusal_is_not_remembered(gate: ConsentGate) -> None:
    opened = fill(gate, MAX_OPEN_APPROVALS)
    assert isinstance(check(gate, text="late"), Refuse)
    assert gate.recent_outcome(canonical_digest(SEND, send_args(text="late"))) is None
    gate.withdraw(opened[0].approval.id)
    assert isinstance(check(gate, text="late"), Ask)


def test_the_cap_refusal_does_not_use_up_an_ask_again(gate: ConsentGate) -> None:
    gate.decline(ask(gate).approval.id, "declined")
    opened = fill(gate, MAX_OPEN_APPROVALS)
    for _ in range(3):
        assert check(gate, ask_again=True) == Refuse("telegram_error", TOO_MANY_MESSAGE)
    assert gate.drain_events() == []
    assert check(gate) == Refuse("declined", DECLINED_MESSAGE)  # the Deny is still remembered
    for approval in opened:
        gate.withdraw(approval.approval.id)
    first = ask(gate, ask_again=True)
    gate.decline(first.approval.id, "declined")
    second = ask(gate, ask_again=True)  # both reopenings are still there
    gate.decline(second.approval.id, "declined")
    assert isinstance(check(gate, ask_again=True), Refuse)


def test_an_unknown_write_kind_is_refused_at_check(gate: ConsentGate) -> None:
    args = {"chat": 1}
    fields = send_fields(ALICE, {"text": "x"})
    decision = gate.check("tg_unknown_tool", canonical_digest("tg_unknown_tool", args), fields)
    assert isinstance(decision, Refuse)
    assert decision.code == "not_found"


def test_the_digest_refuses_floats_inside_lists() -> None:
    with pytest.raises(DigestError):
        canonical_digest(SEND, {"ids": [1, (2, 3.0)]})
    assert canonical_digest(SEND, {"ids": [1, (2, 3)]}) == canonical_digest(
        SEND, {"ids": [1, [2, 3]]}
    )


def test_a_colliding_id_is_drawn_again(gate: ConsentGate, monkeypatch: pytest.MonkeyPatch) -> None:
    first = ask(gate).approval
    draws = iter([first.id, "bbbbbbbbbb"])
    monkeypatch.setattr("telegram_mcp.consent._new_id", lambda: next(draws))
    second = ask(gate, text="another message").approval
    assert second.id == "bbbbbbbbbb"


def test_logout_drops_every_open_approval_unremembered(gate: ConsentGate) -> None:
    opened = fill(gate, 3)
    dropped = gate.drop_open()
    assert [a.id for a in dropped] == [o.approval.id for o in opened]
    assert gate.open_count() == 0
    assert all(gate.recent_outcome(o.approval.args_digest) is None for o in opened)
    assert all(gate.confirm(o.approval.id) is None for o in opened)
