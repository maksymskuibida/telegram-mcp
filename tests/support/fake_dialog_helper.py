"""A stand-in for the dialog window helper, run as a process by tests (never a real window).

It speaks the helper's protocol: it reads the request line, says it is shown, and answers as
``TELEGRAM_MCP_TEST_DIALOG_ANSWER`` says (``deny`` when unset):

- ``allow``, ``deny``, ``deny_all``: answer at once, with the waiting count of the request;
- ``after_update``: wait for one count update, then answer ``deny_all`` with that count;
- ``never``: no answer; leave when the input ends;
- ``unavailable``: leave before saying it is shown (no desktop session);
- ``silent``: never say it is shown, and wait for the input to end;
- ``noisy``: print lines that are not answers (and an answer before "shown"), then deny.

When ``TELEGRAM_MCP_TEST_DIALOG_RECORD`` names a file, the request line is appended to it so a
test can check what the dialog showed."""

from __future__ import annotations

import json
import os
import sys


def say(message: object) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def main() -> int:
    line = sys.stdin.readline()
    record = os.environ.get("TELEGRAM_MCP_TEST_DIALOG_RECORD")
    if record:
        with open(record, "a", encoding="utf-8") as handle:
            handle.write(line)
    request = json.loads(line)
    mode = os.environ.get("TELEGRAM_MCP_TEST_DIALOG_ANSWER", "deny")
    if mode == "unavailable":
        return 3
    if mode == "silent":
        sys.stdin.read()
        return 0
    if mode == "noisy":
        print("this is not JSON", flush=True)
        say({"answer": "allow", "waiting": 0})  # before "shown": ignored
        say(["a", "list"])
    say({"event": "shown"})
    if mode == "noisy":
        say({"answer": "maybe", "waiting": 0})
        say({"answer": "allow", "waiting": -1})
        say({"answer": "deny", "waiting": request["waiting"]})
        return 0
    if mode == "never":
        sys.stdin.read()
        return 0
    if mode == "after_update":
        update = json.loads(sys.stdin.readline())
        say({"answer": "deny_all", "waiting": update["waiting"]})
        return 0
    say({"answer": mode, "waiting": request["waiting"]})
    return 0


if __name__ == "__main__":
    sys.exit(main())
