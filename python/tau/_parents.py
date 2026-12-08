"""A cursor's **parent**: the cursor that started it, read from its label.

An extension that opens a cursor to work for another labels it `kind:P:N`: `P` is the cursor it
works for, `N` a count from 1 (`agent:0:1` from `Agents`, `job:0:1` from `Jobs`). Nothing else
records it, so the label is how a client groups cursors, how `send` finds its default target, and
what a script reads as `parent`.
"""

import re
from collections.abc import Iterable

_STARTED = re.compile(r"^[a-z_]+:(\d+):\d+$")
_SENT = re.compile(r"^\[([^\]\n]+)\] ")


def parent(labels: Iterable[str]) -> int | None:
    """The cursor that started the cursor with these `labels`; `None` if no label says one did.
    It may be closed by now."""
    for label in sorted(labels):
        found = _STARTED.match(label)
        if found is not None:
            return int(found.group(1))
    return None


def name(cursor: int, labels: Iterable[str]) -> str:
    """What to call cursor `cursor` in a message: the label that names its parent, else
    `cursor N`."""
    return next((label for label in sorted(labels) if _STARTED.match(label)), f"cursor {cursor}")


def signed(sender: str, text: str) -> str:
    """`text` as a message that says who sent it: `[sender] text`."""
    return f"[{sender}] {text}"


def unsigned(text: str) -> tuple[str | None, str]:
    """Who sent the message `text`, if it says (`signed`: a label, or `cursor N`), and the text
    without that."""
    found = _SENT.match(text)
    return (None, text) if found is None else (found.group(1), text[found.end() :])
