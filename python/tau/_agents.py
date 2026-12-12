"""`Agents`: the built-in extension that lets the model hand a task to a sub-agent (D24 section 8).

The model gets a tool, `agent(task, to=None)`. A call opens a cursor at the end of the session's
prefix (the root `Config` and the system prompt: a fresh context that shares the prompt-cache
prefix), labelled `agent:P:N`, sends it the task, waits for it to rest, and returns its final
reply as `agent:P:N answered:` and the text. `P` is the id of the cursor whose call it is, `N`
counts that cursor's agents from 1: a client groups children under their parent by reading the
label (docs/guide/conventions.md, CV-04). A finished agent is closed (D17): its label and its
nodes stay in the tree. `to="agent:P:N"` reopens that agent and sends it a follow-up, so it
remembers its earlier work. Several calls in one reply run at once.

An agent's cursor is offered the `tools` option's tools, or every tool except `agent`, so there is
no recursion and no depth counter. What it is offered is an `agent` node (D39, proposed): a
`Custom` node holding `{"tools": [...]}`, written as a value under an unset `Config` under the
calling batch's node (where the caller stood: the agent's place of creation), which the cursor's
reference points at and `pre_sample` reads from the cursor's reference walk at each sample. Two
agents a batch starts with the same tools share the node. Nothing is held in
memory, so an agent a restart cut off, stepped again, is still offered only its tools; a cursor
with no `agent` node on its reference walk (another cursor on the agent's line) is not an agent,
and an agent moved elsewhere is still one. A resumed agent whose `tools` option has changed gets a
new node under its reference, which the reference then names. Nothing else is special about it:
the step limit bounds it, the other extensions' hooks (permissions' questions included) run on
its cursor, and usage counts its replies. If the call is cancelled (the parent is aborted) its
`finally` closes the agent, which aborts it first. It is on by default; `load: {agents: false}`,
or `tau ext disable agents`, removes the tool.
"""

import contextlib
import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Annotated, cast

from tau._code_hooks import first_place
from tau._config import configured
from tau._core import Body, CursorClosed, Ending, Node, NoSuchLabel, Part
from tau._handles import Cursor, NodeHandle, Subject
from tau._lines import prefix_length
from tau._parents import configuration_branch, reply_to, values_of
from tau._tools import ToolError
from tau._value_nodes import canonical_config, value_child
from tau._values import Model

TOOL = "agent"
PREFIX = "agent:"
"""What every agent's label starts with: `agent:P:N` (the module docstring)."""
AGENT = "agent"
"""The kind of the `Custom` node that defines an agent: `{"tools": [...]}`, the tools it is
offered (empty: every tool but `agent`). The agent cursor's reference names the latest one."""


@dataclass(frozen=True)
class Options:
    """`Agents`' options (`extensions.agents`; `/config agents`)."""

    model: Annotated[Model | None, "the model sub-agents use (none: the calling branch's)"] = None
    # A list option's default is a tuple (a dataclass refuses a list); the value is a list.
    tools: Annotated[list[str], "the tools a sub-agent is offered (none: all but `agent`)"] = ()  # pyright: ignore[reportAssignmentType]

    def __post_init__(self) -> None:
        if TOOL in self.tools:
            raise ValueError(f"a sub-agent cannot be offered {TOOL!r}: agents do not nest")

    def missing_tools(self, tools: Sequence[str]) -> dict[str, list[str]]:
        """The option fields that name a tool nothing loaded provides, each with those names: a
        sub-agent would be offered no such tool, and nothing would say so."""
        missing = [name for name in self.tools if name not in tools]
        return {"tools": missing} if missing else {}

    def tool_problems(self, tools: Sequence[str], only: Collection[str] | None = None) -> list[str]:
        """`missing_tools` as sentences, for the fields in `only` (default: all)."""
        if only is not None and "tools" not in only:
            return []
        return [
            f"tools names {name!r}, which no loaded extension provides; the tools are "
            f"{sorted(tools)}"
            for name in self.missing_tools(tools).get("tools", [])
        ]


def _offered(values: Sequence[Node]) -> tuple[str, ...] | None:
    """The tools the last `agent` node on a configuration branch offers; `None` if it has none
    (the cursor is not an agent). `ValueError` for an `agent` node that holds anything else."""
    found = [n.body for n in values if isinstance(n.body, Body.Custom) and n.body.kind == AGENT]
    if not found:
        return None
    body = found[-1]
    assert isinstance(body, Body.Custom)
    value: object = json.loads(body.data)
    tools = cast("dict[str, object]", value).get("tools") if isinstance(value, dict) else None
    if not isinstance(tools, list):
        raise ValueError('an agent node holds {"tools": [...]}, a list of tool names')
    names = cast("list[object]", tools)
    if not all(isinstance(t, str) for t in names):
        raise ValueError('an agent node holds {"tools": [...]}, a list of tool names')
    return tuple(cast("list[str]", names))


def _final(label: str, node: Body) -> str:
    """What a final reply said. `ToolError` if `node` is not one (a reply that asks for tools:
    the agent was stopped, by a step limit) or said nothing."""
    if not isinstance(node, Body.Assistant) or any(isinstance(p, Part.Call) for p in node.parts):
        raise ToolError(f"{label} stopped without a final reply (a step limit?)")
    text = "".join(p.text for p in node.parts if isinstance(p, Part.Text))
    if not text:
        raise ToolError(f"{label} gave an empty reply")
    return text


def _why(label: str, ending: Ending | None) -> str:
    match ending:
        case Ending.Failed(error=error):
            return f"{label} failed: {error}"
        case Ending.Halted(reason=reason):
            return f"{label} was halted: {reason}"
        case Ending.Aborted():
            return f"{label} was aborted"
        case _:
            return f"{label} did not finish ({ending})"


class Agents:
    """Gives the model the `agent` tool (the module docstring)."""

    name = "agents"
    options = Options

    def __init__(self) -> None:
        self.tools = (self.agent,)

    async def pre_sample(self, cursor: Cursor, subject: Subject) -> str | None:
        """Offer an agent's cursor its tools: the `tools` option's, or all but `agent`."""
        offered = _offered(values_of(cursor, cursor.id))
        if offered is not None:
            subject.tools = offered or tuple(t for t in cursor.tools() if t != TOOL)
        return None

    async def agent(
        self,
        node: NodeHandle,
        task: Annotated[str, "everything the agent needs: it sees none of this conversation"],
        to: Annotated[str | None, "an earlier agent to continue, such as agent:0:1"] = None,
    ) -> str:
        """Give a task to a sub-agent that starts with a fresh context and returns its final
        reply. With `to`, send a follow-up to an agent you used before; it remembers its work. It
        ends when it answers: for one that stays and handles messages, start a bot with `code`."""
        options = node.options()
        child, label = (
            self._resume(node, to) if to is not None else self._start(node, options.model)
        )
        try:
            self._define(node, child, tuple(options.tools))
            node.send(child, task)
            ending = await node.rest(child)
            if not isinstance(ending, Ending.Done):
                raise ToolError(_why(label, ending))
            text = _final(label, node.tree.node(node.cursor(child).at).body)
            return f"{label} answered:\n{text}"
        finally:
            with contextlib.suppress(CursorClosed):  # someone closed it while it worked
                await node.close_cursor(child)

    def _start(self, node: NodeHandle, model: str | None) -> tuple[int, str]:
        """A new agent: a cursor at the end of the prefix, on `model` (the branch's own if none;
        a `Config` naming it is put there as a value unless the prefix is on it already, as it is
        not where none is configured, D39: an equal child of the prefix's end is reused, so the
        agents on one model start side by side under one `Config`), labelled `agent:P:N` for the
        calling cursor `P` and the first `N` it has not used."""
        at = self._prefix_end(node)
        wanted = model or node.model()
        if wanted != configured(lambda: node.model(at=at)):
            at = value_child(node, at, canonical_config(wanted, {}))
        child = node.open(at)
        number = 1
        to = reply_to(node)
        while self._labelled(node, f"{PREFIX}{to}:{number}"):
            number += 1
        label = f"{PREFIX}{to}:{number}"
        node.set_label(label, child)
        return child, label

    @staticmethod
    def _prefix_end(node: NodeHandle) -> int:
        walk = node.walk()
        return walk[prefix_length(walk) - 1].id

    def _define(self, node: NodeHandle, child: int, tools: tuple[str, ...]) -> None:
        """Make `child`'s reference name an `agent` node offering `tools`, as a value (D39 section
        1): the first under an unset `Config` under the calling batch's node, where the caller
        stands (the agent's place of creation), a later one under the current reference, and only
        when it differs from what its configuration branch says. A child with no branch (no
        reference, or one on a plain line) starts one. Two agents started from one batch with the
        same tools share the node."""
        reference = node.cursor(child).reference
        values = configuration_branch(node.reference_walk(child))
        if reference is None or values is None:
            under = first_place(node, node.id)
        elif _offered(values) == tools:
            return
        else:
            under = reference
        body = Body.Custom(AGENT, json.dumps({"tools": list(tools)}))
        node.set_reference(child, value_child(node, under, body))

    def _resume(self, node: NodeHandle, label: str) -> tuple[int, str]:
        """The agent `label`: reopened if it is closed, as it is if it is open and at rest (a
        crash left it so)."""
        if not label.startswith(PREFIX) or not self._labelled(node, label):
            raise ToolError(
                f"there is no agent {label!r} (agents are named {PREFIX}P:N, such as {PREFIX}0:1)"
            )
        old = node.label(label)
        if old not in node.cursors():
            return node.reopen(old), label
        if node.cursor(old).busy:
            raise ToolError(f"{label} is still working: wait for its answer")
        return old, label

    @staticmethod
    def _labelled(node: NodeHandle, label: str) -> bool:
        try:
            node.label(label)
        except NoSuchLabel:
            return False
        return True
