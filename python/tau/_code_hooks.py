"""A script's **hooks**: functions it defined that answer a cursor's samples (D37).

`pre_sample(f)` in a script installs `f`, a function the script defined with a top-level `def`;
`unhook(f)` removes it. Each change writes a `Custom` node of kind `code_hooks` beside the reply
that called the script, holding the names installed after it. The hooks of a cursor are those of
the nearest such node beside a node of its **walk**: never of the walks it was made from, so a
job started from a cursor with hooks has none until its own script installs one.

When a sample is due on a cursor with hooks and its walk ends in new input, `CodeMode` answers it
with a `code` call of `f(messages)` for each hook, so no model is asked and the function runs as a
tool call: with every tool, guarded and logged as any script is.
"""

import json
from collections.abc import Sequence
from typing import cast

from tau._core import Body, Node, Tree
from tau._recall import kind_of, seen

CODE_HOOKS = "code_hooks"
"""The kind of the `Custom` node that holds the names of a cursor's hooks."""


def hooks_body(names: Sequence[str]) -> Body:
    """The `Custom` node that says `names` are the hooks installed."""
    return Body.Custom(CODE_HOOKS, json.dumps(list(names)))


def hooks_on(tree: Tree, at: int) -> tuple[str, ...]:
    """The hooks of a cursor on node `at`, in the order to run them. `ValueError` if the node
    that holds them is malformed."""
    for node in reversed(tree.walk(at)):
        for child in reversed(tree.children(node.id)):
            body = tree.node(child).body
            if isinstance(body, Body.Custom) and body.kind == CODE_HOOKS:
                names: object = json.loads(body.data)
                if not isinstance(names, list):
                    raise ValueError("a code_hooks node's data is a JSON list of names")
                return tuple(str(name) for name in cast("list[object]", names))
    return ()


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


def hook_source(names: Sequence[str]) -> str:
    """The script that runs the hooks `names` on the new messages."""
    return "\n".join(f"{name}(messages)" for name in names)
