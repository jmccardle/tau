"""A cursor's **parent**: the cursor that started it, read from its label.

An extension that opens a cursor to work for another labels it `kind:P:N`: `P` is the cursor it
reports to, `N` a count from 1 (`agent:0:1` from `Agents`, `job:0:1` from `Jobs`). Nothing else
records it, so the label is how a client groups cursors, how `send` finds its default target, and
what a script reads as `parent`.

`P` is `reply_to` of the call that opened the cursor: the calling cursor if it can read a
message, else that cursor's own parent. A cursor with a model can read. A job cannot, unless it
runs a script that set `job_can_read` (which installing a hook does): so what a job starts
reports past it, to the cursor that can act on it.
"""

import json
import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

from tau._core import Body, Tree

if TYPE_CHECKING:
    from tau._handles import NodeHandle

JOB = "job"
"""The kind of the `Custom` node a job's cursor starts on (`tau._jobs`)."""
CODE_READS = "code_reads"
"""The kind of the `Custom` node that records a script's `job_can_read`."""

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


def nearest_beside(tree: Tree, at: int, kind: str) -> str | None:
    """The data of the nearest `Custom` node of `kind` hung beside a node of the cursor's own
    history: the walk of `at`, then the walks its nodes were made from (a compacted or pruned
    line keeps what the line before it had), nearest first. Never past a `job` node to the
    branch that started the job: a job starts with nothing of its starter's. `None` if there is
    none."""
    seen: set[int] = set()
    pending = [at]
    while pending:
        for node in reversed(tree.walk(pending.pop(0))):
            if node.id in seen:
                break
            seen.add(node.id)
            for child in reversed(tree.children(node.id)):
                body = tree.node(child).body
                if isinstance(body, Body.Custom) and body.kind == kind:
                    return body.data
            if not (isinstance(node.body, Body.Custom) and node.body.kind == JOB):
                pending.extend(n for n in (node.derived_from, node.copied_from) if n is not None)
    return None


def reads(tree: Tree, at: int) -> bool:
    """Whether the script of a job on node `at` said it reads its messages (`job_can_read`):
    the nearest `code_reads` node (`nearest_beside`); `False` if there is none."""
    data = nearest_beside(tree, at, CODE_READS)
    return data is not None and json.loads(data) is True


def reply_to(node: "NodeHandle") -> int:
    """The cursor that what the batch of `node` starts reports to (the module docstring)."""
    job = any(isinstance(n.body, Body.Custom) and n.body.kind == JOB for n in node.walk())
    if not job or reads(node.tree, node.id):
        return node.cursor_id
    own = parent(node.cursor(node.cursor_id).labels)
    return node.cursor_id if own is None else own
