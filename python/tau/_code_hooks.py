"""A script's **hooks**: functions it defined that answer a cursor's samples (D37).

`pre_sample(f)` in a script installs `f`, a function the script defined with a top-level `def`;
`unhook(f)` removes it. Each change is part of the cursor's definition (D39, proposed): a
`Custom` node of kind `code_hooks` is appended under the cursor's reference, and the reference
moves to it (`extend`). It holds each hook installed after the change, as its name and the source
of its `def`. The hooks of a cursor are those of the last such node on its **reference walk**
(`hooks_on`), so they go where the cursor goes: a cursor moved, compacted or pruned keeps them, a
cursor that only stands on a line where another installed hooks has none, and a job has none
until its own script installs one (its reference walk starts at its `job` node, not at its
starter's).

When a sample is due on a cursor with hooks and its walk ends in new input, `CodeMode` answers it
with a `code` call of `f(messages)` for each hook, so no model is asked and the function runs as a
tool call: with every tool, guarded and logged as any script is. A script's variables stay on the
context walk (D35 §4), so where the cursor now stands `f` may not be defined: the call then runs
the source the definition holds first (`hook_source`).
"""

import json
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, cast

from tau._core import Body, Node
from tau._lines import prefix_length
from tau._parents import nearest
from tau._recall import kind_of, seen

if TYPE_CHECKING:
    from tau._handles import TreeHandle

CODE_HOOKS = "code_hooks"
"""The kind of the `Custom` node that holds a cursor's hooks, each a name and its source."""
HOOK_CALL = "hook"
"""What the id of the `code` call that runs a cursor's hooks starts with."""
_MALFORMED = "a code_hooks node's data is a JSON list of hooks, each {name, source} as text"


def hooks_body(hooks: Sequence[tuple[str, str]]) -> Body:
    """The `Custom` node that says `hooks`, each `(name, source)`, are the hooks installed."""
    return Body.Custom(
        CODE_HOOKS, json.dumps([{"name": name, "source": source} for name, source in hooks])
    )


def hooks_on(definition: Sequence[Node]) -> tuple[tuple[str, str], ...]:
    """The hooks of the cursor whose reference walk is `definition`, each `(name, source)`, in
    the order to run them. `ValueError` if the node that holds them is malformed."""
    data = nearest(definition, CODE_HOOKS)
    if data is None:
        return ()
    value: object = json.loads(data)
    if not isinstance(value, list):
        raise ValueError(_MALFORMED)
    hooks: list[tuple[str, str]] = []
    for item in cast("list[object]", value):
        record = cast("dict[str, object]", item) if isinstance(item, dict) else {}
        name, source = record.get("name"), record.get("source")
        if not (isinstance(name, str) and isinstance(source, str)):
            raise ValueError(_MALFORMED)
        hooks.append((name, source))
    return tuple(hooks)


def extend(handle: "TreeHandle", cursor: int, body: Body) -> int:
    """Add `body` to `cursor`'s definition (D39 §1): append it under the cursor's reference and
    move the reference to it, so it is read before what was there. Returns the new node."""
    under = handle.cursor(cursor).reference
    if under is None:
        # D39 §2 hangs a first definition under an unset Config at the root; until that is
        # built it hangs under the end of the prefix of the line the cursor stands on.
        walk = handle.tree.walk(handle.cursor(cursor).at)
        under = walk[prefix_length(walk) - 1].id
    node = handle.append(under, body)
    handle.set_reference(cursor, node)
    return node


def new_messages(walk: Sequence[Node]) -> list[dict[str, object]]:
    """The input at the end of `walk` no reply has answered yet, oldest first, each as a
    script's `walk()` gives a node."""
    found: list[dict[str, object]] = []
    for node in reversed(walk):
        kind = kind_of(node.body)
        if kind in {"assistant", "results"}:
            break
        if kind == "user":
            found.append(seen(node))
    return found[::-1]


def hook_source(hooks: Sequence[tuple[str, str]], defined: Collection[str]) -> str:
    """The script that runs `hooks` on the new messages, where `defined` are the names defined
    where the cursor stands: the source of each hook not among them, then a call of each."""
    missing = [source for name, source in hooks if name not in defined]
    return "\n".join([*missing, *(f"{name}(messages)" for name, _ in hooks)])
