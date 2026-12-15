"""A script's **hooks**: functions it defined that answer a cursor's samples (D37, D39 section 4).

`pre_sample(f)` in a script installs `f`, a function the script defined with a top-level `def`;
`unhook(f)` removes it. The hooks one `code` call installed are a **hook group**: they share one
state, the `code_state` node (`tau._code_state`) that the call left when it ended. Each change is
part of the cursor's **configuration branch** (D39 section 1, `tau._parents.configuration_branch`):
a `Custom` node of kind `code_hooks` is written under the cursor's reference as a value
(`tau._value_nodes`), and the reference moves to it. It holds every group: a JSON list of
`{"hooks": [name, ...], "state": id, "reach": [tool, ...]}`. The hooks of a cursor are those of
the last such node on its configuration branch (`groups_on`), so they go where the cursor goes: a
cursor moved, compacted or pruned keeps them, a cursor that only stands on a line where another
installed hooks has none, and so has a cursor whose reference walk has no configuration branch.

When a sample is due on a cursor with hooks and its walk ends in new input, `CodeMode` answers it
with a `code` call of `f(messages)` for each hook (`hook_source`), so no model is asked and the
functions run as a tool call, guarded and logged as any script is. Each group runs in a namespace
of its own, restored from its state, whatever the line where the cursor stands defines, and
reaches only its **reach** (D37 §2, proposed): when the offer of the `code` call that installed
it was narrowed, the tools that call could call, captured then (a call of another answers `tool
not offered: X`); else every tool, one registered later too (the group records no `reach`). A
hook installed in a firing joins the firing's group, so it reaches no more. A group written
before reach was recorded has none, and reaches every tool, as it did.

A cursor with no configuration branch (no reference, or one whose walk has no unset `Config` but
the session's root) has its first value hung under an unset `Config` where it was made
(`first_place`, `definition_end`): the branch starts there.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from tau._core import Body, Config, Node
from tau._parents import JOB, configuration_branch, nearest
from tau._reach import reach_of
from tau._recall import kind_of, seen
from tau._value_nodes import value_child

if TYPE_CHECKING:
    from tau._handles import TreeHandle

CODE_HOOKS = "code_hooks"
"""The kind of the `Custom` node that holds a cursor's hook groups."""
HOOK_CALL = "hook"
"""What the id of the `code` call that runs a cursor's hooks starts with."""
_MALFORMED = (
    'a code_hooks node\'s data is a JSON list of hook groups, each {"hooks": [names], '
    '"state": the id of a code_state node, "reach": [tool names]}'
)


@dataclass(frozen=True)
class Group:
    """A **hook group**: the `hooks` one `code` call installed, by name in the order they were
    installed, `state`, the id of the `code_state` node they run from, and `reach`, the names of
    the tools they may call (`None`: every tool, for a group written before reach was kept)."""

    hooks: tuple[str, ...]
    state: int
    reach: tuple[str, ...] | None


def hooks_body(groups: Sequence[Group]) -> Body:
    """The `Custom` node that says `groups` are the hooks installed."""
    data = [_record(g) for g in groups]
    return Body.Custom(CODE_HOOKS, json.dumps(data))


def _record(group: Group) -> dict[str, object]:
    record: dict[str, object] = {"hooks": list(group.hooks), "state": group.state}
    if group.reach is not None:
        record["reach"] = list(group.reach)
    return record


def _group(item: object) -> Group:
    record = cast("dict[str, object]", item) if isinstance(item, dict) else {}
    hooks, state = record.get("hooks"), record.get("state")
    names = cast("list[object]", hooks) if isinstance(hooks, list) else None
    if names is None or not all(isinstance(n, str) for n in names):
        raise ValueError(_MALFORMED)
    if not isinstance(state, int) or isinstance(state, bool):
        raise ValueError(_MALFORMED)
    return Group(tuple(cast("list[str]", names)), state, reach_of(record, _MALFORMED))


def groups_on(values: Sequence[Node]) -> tuple[Group, ...]:
    """The hook groups of the cursor whose configuration branch is `values`, in the order they
    run. `ValueError` if the node that holds them is malformed."""
    data = nearest(values, CODE_HOOKS)
    if data is None:
        return ()
    value: object = json.loads(data)
    if not isinstance(value, list):
        raise ValueError(_MALFORMED)
    return tuple(_group(item) for item in cast("list[object]", value))


def hook_names(groups: Sequence[Group]) -> list[str]:
    """Every hook of `groups`, in the order they run."""
    return [name for group in groups for name in group.hooks]


def first_place(handle: "TreeHandle", place: int) -> int:
    """The node a cursor's configuration branch starts at (D39 section 1): an unset `Config`, as
    a value, under `place`, the cursor's place of creation."""
    return value_child(handle, place, Body.Config(Config(None)))


def opened_at(handle: "TreeHandle", cursor: int) -> int:
    """Where `cursor` was opened: the node of its first move (the one that opened it). A cursor
    the session made with no such move was made by no cursor: the root of the line it is on."""
    state = handle.cursor(cursor)
    found = next((move.to for move in state.moves if move.from_ is None), None)
    return handle.tree.walk(state.at)[0].id if found is None else found


def definition_end(handle: "TreeHandle", cursor: int) -> int:
    """The node `cursor`'s configuration branch goes on under: its reference, or, for a cursor
    with no branch (no reference, or one whose walk has no unset `Config` but the session's
    root), an unset `Config` where it was opened (`first_place`): a value is never hung under a
    line node, where it would be read as an event."""
    under = handle.cursor(cursor).reference
    if under is None or configuration_branch(handle.reference_walk(cursor)) is None:
        return first_place(handle, opened_at(handle, cursor))
    return under


def extend(handle: "TreeHandle", cursor: int, body: Body, *, value: bool) -> int:
    """Add `body` to `cursor`'s configuration branch (D39 section 1) under its reference, and
    move the reference to it, so it is read before what was there. A `value` is written once under
    a node (`tau._value_nodes`); anything else is appended. A cursor with no branch starts one
    with an unset `Config` where it was opened (`definition_end`). Returns the node."""
    under = definition_end(handle, cursor)
    node = value_child(handle, under, body) if value else handle.append(under, body)
    handle.set_reference(cursor, node)
    return node


def new_messages(walk: Sequence[Node]) -> list[dict[str, object]]:
    """The input at the end of `walk` no reply has answered yet, oldest first, each as a
    script's `walk()` gives a node. A `job` node ends it too: what is above it is the conversation
    that led to the job, sent to nobody."""
    found: list[dict[str, object]] = []
    for node in reversed(walk):
        kind = kind_of(node.body)
        if kind in {"assistant", "results"} or nearest([node], JOB) is not None:
            break
        if kind == "user":
            found.append(seen(node))
    return found[::-1]


def calls_of(hooks: Sequence[str]) -> str:
    """The script that runs `hooks` on the new messages: a call of each, in order."""
    return "\n".join(f"{name}(messages)" for name in hooks)


def hook_source(groups: Sequence[Group]) -> str:
    """The source of the `code` call that runs `groups`: a call of each hook, in order. Each
    group's calls run in that group's namespace."""
    return calls_of(hook_names(groups))
