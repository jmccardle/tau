"""What is read of a session by its words: a node's text, a branch's lineage, and `Recall`, the
built-in extension whose `recall` tool searches (D38).

The **text** of a node is what a person would call its words: a `System` or `User` node's text,
an `Assistant` node's text parts (not its reasoning, not its calls), a `Results` node's outcomes,
a slot's text, and the outcome a call log holds. Any other node has none. `Tree.search` reads
the first four: a `Custom` node is read by its id, never found by its words.

The **lineage** of a node is its walk, then the walks its nodes were made from (`derived_from`,
`copied_from`: what compaction, prune and `/clear` leave behind), followed until nothing new
turns up, nearest first. `Tree.search` calls the same nodes the node's history.
"""

import json
import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Annotated, Literal, cast

from tau._core import Author, Body, Node, Outcome, Part, Tree
from tau._handles import NodeHandle
from tau._parents import unsigned

SLOT = "slot"
"""The kind of a `Custom` node that holds stored text."""
CODE_CALL = "code_call"
"""The kind of a `Custom` node that logs one call a script made."""
CODE_STATE = "code_state"
"""The kind of a `Custom` node that holds a script's definitions and variables."""
_WORD = re.compile(r"\w+")
_LISTED = re.compile(r"^node (\d+) \(", re.MULTILINE)
NOTHING_FOUND = "nothing found"
"""What `recall` answers when no node holds a word of the query."""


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


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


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


def ids(listing: str) -> list[int]:
    """The node ids of what `recall` answered (`listed`), in its order."""
    return [int(i) for i in _LISTED.findall(listing)]


@dataclass(frozen=True)
class Options:
    """`Recall`'s options (`extensions.recall`; `/config recall`): BM25's two numbers."""

    k1: Annotated[float, "how much a repeated word adds (0: a node holds a word or not)"] = 1.2
    b: Annotated[float, "how much a long text is marked down, 0 (not at all) to 1"] = 0.75

    def __post_init__(self) -> None:
        # The rules and wording of core's `Tuning::check` (`Tree.search` refuses the same
        # numbers); a test holds the two together.
        if not (math.isfinite(self.k1) and self.k1 >= 0):
            raise ValueError(f"recall.k1 must be finite and at least 0, not {self.k1}")
        if not 0 <= self.b <= 1:
            raise ValueError(f"recall.b must be from 0 to 1, not {self.b}")


class Recall:
    """Gives the model the `recall` tool: a search of the session by words (the module
    docstring; `Tree.search`)."""

    name = "recall"
    options = Options

    def __init__(self) -> None:
        self.tools = (self.recall,)

    async def recall(
        self,
        node: NodeHandle,
        query: Annotated[str, "words to look for"],
        scope: Annotated[
            Literal["history", "session"],
            "history: this conversation, and what it was compacted from; session: all of it",
        ] = "history",
        limit: Annotated[int, "the most nodes to return"] = 5,
    ) -> str:
        """Search earlier messages and tool results by keyword. Answers the best matches, one
        per line, as `node ID (kind): excerpt`."""
        if scope not in {"history", "session"}:
            raise ValueError(f'scope is "history" or "session", not {scope!r}')
        if limit < 1:
            raise ValueError(f"limit must be 1 or more, not {limit}")
        tuned: Options = node.options()
        at = node.id if scope == "history" else None
        # One more than asked: the reply that makes this call holds the query's words too.
        found = node.tree.search(query, at, limit=limit + 1, k1=tuned.k1, b=tuned.b)
        nodes = [node.tree.node(i) for i in found if i != node.id][:limit]
        return listed(nodes, query) if nodes else NOTHING_FOUND


def script_recall(tool: Callable[..., str]) -> Callable[..., list[int]]:
    """A script's `recall` (`tau._code_mode`): the `recall` tool's call, answering the ids of what
    it found."""

    def recall(query: str, scope: str = "history", limit: int = 5) -> list[int]:
        """The ids of the nodes whose text best matches `query`, best first, from the `"history"`
        of this branch or the whole `"session"`; read one with `slots[id]`."""
        return ids(tool(query=query, scope=scope, limit=limit))

    return recall
