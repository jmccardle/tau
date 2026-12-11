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
import threading
from collections.abc import Iterable
from typing import TYPE_CHECKING, cast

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


class _Beside:
    """Where the `Custom` nodes of each kind hang in one tree: kind, then the node a `Custom` node
    is a child of, then the ids of those children, oldest first. A node is written once and never
    changed or removed, and its id is the next free one (`Tree.__len__`), so the index is complete
    up to `scanned` and a later call reads only the nodes added since. Every fork, undo, compaction
    or resume only adds nodes, so none of them can make an entry stale."""

    def __init__(self, tree: Tree) -> None:
        self.tree = (
            tree  # held, so `_indexes` can key on its id: that id is not reused while we live
        )
        self.scanned = 0
        self.kinds: dict[str, dict[int, list[int]]] = {}
        self.lock = threading.Lock()

    def sync(self) -> None:
        """Read the nodes added since the last call."""
        with self.lock:
            for id in range(self.scanned, len(self.tree)):
                node = self.tree.node(id)
                body = node.body
                if isinstance(body, Body.Custom) and node.parent is not None:
                    self.kinds.setdefault(body.kind, {}).setdefault(node.parent, []).append(id)
            self.scanned = len(self.tree)

    def of(self, kind: str) -> dict[int, list[int]]:
        """The children of each node that are `Custom` nodes of `kind`, as of now."""
        self.sync()
        return self.kinds.get(kind, {})


_INDEXES_KEPT = 4
_indexes: dict[int, _Beside] = {}
_indexes_lock = threading.Lock()


def _index(tree: Tree) -> _Beside:
    """The index of `tree`, made on its first use. The last few trees are kept, newest use last."""
    with _indexes_lock:
        found = _indexes.pop(id(tree), None)
        if found is None:
            found = _Beside(tree)
        _indexes[id(tree)] = found
        while len(_indexes) > _INDEXES_KEPT:
            del _indexes[next(iter(_indexes))]
        return found


def nodes_of(tree: Tree, kind: str) -> list[int]:
    """The ids of the `Custom` nodes of `kind` in `tree` that have a parent, oldest first."""
    return sorted(id for ids in _index(tree).of(kind).values() for id in ids)


def nearest_beside(tree: Tree, at: int, kind: str) -> str | None:
    """The data of the nearest `Custom` node of `kind` hung beside a node of the cursor's own
    history: the walk of `at`, then the walks its nodes were made from (a compacted or pruned
    line keeps what the line before it had), nearest first. Never past a `job` node to the
    branch that started the job: a job starts with nothing of its starter's. `None` if there is
    none.

    What hangs beside which node is read once per node (`_Beside`), so a session with no node of
    `kind` costs nothing to ask and one with some costs a walk, never a read of each node's
    children."""
    tree.node(at)  # `NoSuchNode`, as the walk would say, even when there is nothing to find
    beside = _index(tree).of(kind)
    if not beside:
        return None
    seen: set[int] = set()
    pending = [at]
    while pending:
        for node in reversed(tree.walk(pending.pop(0))):
            if node.id in seen:
                break
            seen.add(node.id)
            if node.id in beside:
                body = tree.node(beside[node.id][-1]).body
                assert isinstance(body, Body.Custom)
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
    labels = node.cursor(node.cursor_id).labels
    if not _is_job(labels, node) or reads(node.tree, node.id):
        return node.cursor_id
    own = parent(labels)
    return node.cursor_id if own is None else own


def _is_job(labels: Iterable[str], node: "NodeHandle") -> bool:
    """Whether the cursor of `node`, which carries `labels`, is a job: it carries the label that
    a `job` node on its walk records. Another cursor on a job's line is not one."""
    carried = set(labels)
    for n in node.walk():
        if isinstance(n.body, Body.Custom) and n.body.kind == JOB:
            data: object = json.loads(n.body.data)
            if isinstance(data, dict) and cast("dict[str, object]", data).get("label") in carried:
                return True
    return False
