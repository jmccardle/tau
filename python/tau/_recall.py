"""What code mode reads of a session: a node's text, a branch's history, and a keyword search.

The **text** of a node is what a person would call its words: a `System` or `User` node's text,
an `Assistant` node's text parts (not its reasoning, not its calls), a `Results` node's outcomes,
a slot's text, and the outcome a call log holds. Any other node has none.

The **history** of a node is its walk, then the walks its nodes were made from (`derived_from`,
`copied_from`: what compaction, prune and `/clear` leave behind), followed until nothing new
turns up, nearest first; with each `Assistant` node, the side nodes code mode hung beside it.
A node that was copied forward is in it once, as the copy. It never reaches a sub-agent's branch:
nothing on the walk was made from one.

`search` ranks nodes by BM25 over their text.
"""

import json
import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import cast

from tau._core import Author, Body, Node, Outcome, Part, Tree
from tau._parents import unsigned

SLOT = "slot"
"""The kind of a `Custom` node that holds stored text."""
CODE_CALL = "code_call"
"""The kind of a `Custom` node that logs one call a script made."""
CODE_STATE = "code_state"
"""The kind of a `Custom` node that holds a script's definitions and variables."""
_SIDE = (SLOT, CODE_CALL)
_WORD = re.compile(r"\w+")
_K1 = 1.5
_B = 0.75


def call_log(tool: str, args_raw: str, outcome: Outcome) -> Body:
    """The node that logs a call a script made: the tool, its arguments, what it answered."""
    said: dict[str, object]
    if isinstance(outcome, Outcome.Ok):
        said = {"ok": outcome.value, "images": len(outcome.images)}
    elif isinstance(outcome, Outcome.Err):
        said = {"err": outcome.error}
    else:
        said = {"interrupted": True}
    return Body.Custom(CODE_CALL, json.dumps({"tool": tool, "args": args_raw, **said}))


def _logged(data: str) -> str:
    try:
        value: object = json.loads(data)
    except ValueError:
        return ""
    if not isinstance(value, dict):
        return ""
    record = cast("dict[str, object]", value)
    said = record.get("ok", record.get("err", ""))
    return said if isinstance(said, str) else ""


def text_of(body: Body) -> str:
    """The text of a node with this body (the module docstring); `""` if it has none."""
    if isinstance(body, Body.System | Body.User):
        return body.text
    if isinstance(body, Body.Assistant):
        return "\n".join(p.text for p in body.parts if isinstance(p, Part.Text))
    if isinstance(body, Body.Results):
        said = (
            o.value if isinstance(o, Outcome.Ok) else o.error if isinstance(o, Outcome.Err) else ""
            for _, o, _ in body.outcomes
        )
        return "\n".join(said)
    if isinstance(body, Body.Custom):
        if body.kind == SLOT:
            return body.data
        if body.kind == CODE_CALL:
            return _logged(body.data)
    return ""


def kind_of(body: Body) -> str:
    """A node's kind as one word: `user`, `results`, or a `Custom` node's own kind."""
    return body.kind if isinstance(body, Body.Custom) else type(body).__name__.lower()


def author_name(by: Author) -> str:
    """An author as a script reads it: `frontend:NAME`, `extension:NAME`, `provider`, `tools`
    or `core`."""
    kind = type(by).__name__.lower()
    if isinstance(by, Author.Frontend):
        return f"{kind}:{by.client}"
    if isinstance(by, Author.Extension):
        return f"{kind}:{by.name}"
    return kind


def author_of(node: Node) -> str:
    """Who wrote `node` (`author_name`)."""
    return author_name(node.by)


def seen(node: Node) -> dict[str, object]:
    """`node` as a script's `walk()` gives it: its `id`, `kind` (`kind_of`), `by` (`author_of`),
    `text` (`text_of`), `sender` (who a message from another cursor says sent it, else `None`;
    the text is then without the `[sender] ` it began with) and, for a reply that calls tools,
    `calls` as `(tool, arguments)` pairs."""
    body = node.body
    parts = body.parts if isinstance(body, Body.Assistant) else []
    text = text_of(body)
    sender = None
    if isinstance(body, Body.User) and isinstance(node.by, Author.Extension):
        sender, text = unsigned(text)
    return {
        "id": node.id,
        "kind": kind_of(body),
        "by": author_of(node),
        "text": text,
        "sender": sender,
        "calls": [(p.tool, p.args_raw) for p in parts if isinstance(p, Part.Call)],
    }


def lineage(tree: Tree, at: int) -> list[Node]:
    """The walk of `at` and the walks its nodes were made from, nearest first, each node once."""
    seen: set[int] = set()
    found: list[Node] = []
    pending = [at]
    while pending:
        for node in reversed(tree.walk(pending.pop(0))):
            if node.id in seen:
                break  # so is everything above it
            seen.add(node.id)
            found.append(node)
            pending.extend(n for n in (node.derived_from, node.copied_from) if n is not None)
    return found


def _beside(tree: Tree, node: int) -> list[Node]:
    """The side nodes hung beside `node`: its slot and call-log children, and theirs."""
    found: list[Node] = []
    pending = [node]
    while pending:
        for child in tree.children(pending.pop()):
            made = tree.node(child)
            if isinstance(made.body, Body.Custom) and made.body.kind in _SIDE:
                found.append(made)
                pending.append(child)
    return found


def history(tree: Tree, at: int) -> list[Node]:
    """The history of `at` (the module docstring), nearest first."""
    nodes = lineage(tree, at)
    copied = {n.copied_from for n in nodes}
    found: list[Node] = []
    for node in nodes:
        if isinstance(node.body, Body.Assistant):
            found.extend(_beside(tree, node.id))
        if node.id not in copied:
            found.append(node)
    return found


def everything(tree: Tree) -> list[Node]:
    """Every node of the session."""
    return [tree.node(i) for i in range(len(tree))]


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def search(nodes: Iterable[Node], query: str, limit: int) -> list[Node]:
    """The `limit` nodes whose text best matches `query`'s words (BM25), best first; between
    equals, the newer node. A node that holds none of the words is never returned."""
    asked = set(_words(query))
    held = [(n, Counter(_words(text_of(n.body)))) for n in nodes]
    held = [(n, words) for n, words in held if words]
    if not asked or not held:
        return []
    average = sum(sum(words.values()) for _, words in held) / len(held)
    holding = {word: sum(1 for _, words in held if word in words) for word in asked}
    scored: list[tuple[float, int, Node]] = []
    for node, words in held:
        length = sum(words.values())
        score = 0.0
        for word in asked & words.keys():
            rarity = math.log(1 + (len(held) - holding[word] + 0.5) / (holding[word] + 0.5))
            seen = words[word]
            score += rarity * seen * (_K1 + 1) / (seen + _K1 * (1 - _B + _B * length / average))
        if score > 0:
            scored.append((score, node.id, node))
    scored.sort(key=lambda s: (-s[0], -s[1]))
    return [node for _, _, node in scored[:limit]]


def snippet(text: str, query: str, width: int = 160) -> str:
    """About `width` characters of `text` on one line, around the first of `query`'s words."""
    flat = " ".join(text.split())
    lowered = flat.lower()
    starts = [i for i in (lowered.find(w) for w in _words(query)) if i >= 0]
    start = max(0, min(starts, default=0) - width // 4)
    cut = flat[start : start + width]
    return ("…" if start else "") + cut + ("…" if start + width < len(flat) else "")


def listed(nodes: Sequence[Node], query: str) -> str:
    """The found nodes as a model reads them: one per line, `node ID (kind): snippet`."""
    return "\n".join(
        f"node {n.id} ({kind_of(n.body)}): {snippet(text_of(n.body), query)}" for n in nodes
    )
