"""A cursor's **parent**: the cursor that started it, read from its label.

An extension that opens a cursor to work for another labels it `kind:P:N`: `P` is the cursor it
reports to, `N` a count from 1 (`agent:0:1` from `Agents`, `job:0:1` from `Jobs`). Nothing else
records it, so the label is how a client groups cursors, how `send` finds its default target, and
what a script reads as `parent`.

`P` is `reply_to` of the call that opened the cursor: the calling cursor if it can read a
message, else that cursor's own parent. A cursor with a model can read. A job cannot, unless it
runs a script that set `job_can_read` (which installing a hook does): so what a job starts
reports past it, to the cursor that can act on it. Whether a cursor is a job, and whether its
script reads, are read from its label and its **reference walk** (D39, proposed), never from
where it stands.

A reference walk is read in two parts (D39 section 1, proposed): the nodes above the unset
`Config` nearest its end are events (a job's `job` node is one), and the nodes below it, the
cursor's **configuration branch** (`configuration_branch`), are its values: its hooks, its
tools, its settings, whether its script reads.
"""

import json
import re
import threading
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, cast

from tau._core import Body, Node, Tree

if TYPE_CHECKING:
    from tau._handles import NodeHandle, TreeHandle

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


class _Kinds:
    """The ids of the `Custom` nodes of each kind in one tree, oldest first. A node is written
    once and never changed or removed, and its id is the next free one (`Tree.__len__`), so the
    index is complete up to `scanned` and a later call reads only the nodes added since. Every
    branch, undo, compaction or resume only adds nodes, so none of them can make it stale."""

    def __init__(self, tree: Tree) -> None:
        self.tree = tree  # held, so `_indexes` can key on its id, which is not reused meanwhile
        self.scanned = 0
        self.kinds: dict[str, list[int]] = {}
        self.lock = threading.Lock()

    def of(self, kind: str) -> list[int]:
        """The ids of the `Custom` nodes of `kind` that have a parent, as of now."""
        with self.lock:
            for id in range(self.scanned, len(self.tree)):
                node = self.tree.node(id)
                body = node.body
                if isinstance(body, Body.Custom) and node.parent is not None:
                    self.kinds.setdefault(body.kind, []).append(id)
            self.scanned = len(self.tree)
            return list(self.kinds.get(kind, []))


_INDEXES_KEPT = 4
_indexes: dict[int, _Kinds] = {}
_indexes_lock = threading.Lock()


def _index(tree: Tree) -> _Kinds:
    """The index of `tree`, made on its first use. The last few trees are kept, newest use last."""
    with _indexes_lock:
        found = _indexes.pop(id(tree), None)
        if found is None:
            found = _Kinds(tree)
        _indexes[id(tree)] = found
        while len(_indexes) > _INDEXES_KEPT:
            del _indexes[next(iter(_indexes))]
        return found


def nodes_of(tree: Tree, kind: str) -> list[int]:
    """The ids of the `Custom` nodes of `kind` in `tree` that have a parent, oldest first."""
    return _index(tree).of(kind)


def nearest(walk: Sequence[Node], kind: str) -> str | None:
    """The data of the last `Custom` node of `kind` on `walk` (a cursor's reference walk, D39:
    later nodes are read first); `None` if there is none."""
    for node in reversed(walk):
        if isinstance(node.body, Body.Custom) and node.body.kind == kind:
            return node.body.data
    return None


def configuration_branch(walk: Sequence[Node]) -> list[Node] | None:
    """The **configuration branch** of the reference walk `walk` (D39 section 1, proposed): the
    nodes below the unset `Config` nearest its end, which are the cursor's values; the nodes above
    it are events. `None` where `walk` has no unset `Config` but a root (a node with no parent):
    a session's root starts no branch, and a session written before its root was unset has no
    unset `Config` on its lines at all. Such a cursor has no values. `[]` for a branch that has
    begun and holds nothing yet (a reference on the unset `Config` itself)."""
    for index in range(len(walk) - 1, -1, -1):
        node = walk[index]
        body = node.body
        if isinstance(body, Body.Config) and body.config.data is None and node.parent is not None:
            return list(walk[index + 1 :])
    return None


def values_of(handle: "TreeHandle", cursor: int) -> list[Node]:
    """The configuration branch of `cursor`'s reference walk; empty where it has none."""
    return configuration_branch(handle.reference_walk(cursor)) or []


def reads(values: Sequence[Node]) -> bool:
    """Whether the script of the cursor whose configuration branch is `values` said it reads its
    messages (`job_can_read`): the nearest `code_reads` node on it; `False` if there is none."""
    data = nearest(values, CODE_READS)
    return data is not None and json.loads(data) is True


def reply_to(node: "NodeHandle") -> int:
    """The cursor that what the batch of `node` starts reports to (the module docstring). Read
    from the cursor's labels and its reference walk, never from where it stands."""
    labels = node.cursor(node.cursor_id).labels
    definition = node.reference_walk(node.cursor_id)
    if not _is_job(labels, definition) or reads(configuration_branch(definition) or []):
        return node.cursor_id
    own = parent(labels)
    return node.cursor_id if own is None else own


def _is_job(labels: Iterable[str], definition: Sequence[Node]) -> bool:
    """Whether a cursor that carries `labels` and has the reference walk `definition` is a job:
    it carries the label that a `job` node on that walk records. Where it stands says nothing."""
    carried = set(labels)
    for n in definition:
        if isinstance(n.body, Body.Custom) and n.body.kind == JOB:
            data: object = json.loads(n.body.data)
            if isinstance(data, dict) and cast("dict[str, object]", data).get("label") in carried:
                return True
    return False
