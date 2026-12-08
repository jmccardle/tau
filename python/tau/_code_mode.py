"""`CodeMode`: the built-in extension that lets the model write a script over its tools (D35).

Three tools:

- `store(text)` keeps text in a **slot**, a `Custom` node beside the reply that made the call,
  and answers its node id. A slot is never sent to the model; it is read back by id.
- `recall(query, scope, limit)` finds nodes by their words (`tau._recall`): in the cursor's
  **history** (its walk and what that was compacted or pruned from), or the whole **session**.
- `code(source)` runs a Python script (`tau._code_run`). In it every other tool the step was
  offered is a function of the same name and arguments, called through that tool's hooks
  (`ToolCaller`), so `permissions` and every other guard judge a script's calls as they judge
  the model's. `store`, `recall` and `slots` are Python's own there: `store(value)` answers an
  `int`, `recall(...)` a list of them, `slots[id]` a node's text, `walk()` the conversation as a
  list of nodes. `parent` is the number of the cursor that started this one (`tau._parents`),
  `None` if none did. `code` is not among the functions: a script cannot run a script.

What a script does is logged beside the reply that called `code`, never on the walk: one
`code_call` node per tool call, in order, each under the last; the slots it stores, in the same
line; and one `code_state` node (`tau._code_state`) with what it leaves for the next script. The
call itself answers as any tool does: what the script printed, then the value of its last
expression.

Off until turned on (`tau ext enable code`): it runs the model's code in the driver's process.
"""

import asyncio
import inspect
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from tau._code_run import (
    Ran,
    Run,
    Script,
    Stopped,
    ToolFailed,
    modules,
    safe_builtins,
    tool_function,
)
from tau._code_state import NAMESPACE, Result, latest, restore, save
from tau._core import Body, NoSuchNode, Outcome
from tau._handles import NodeHandle
from tau._parents import parent
from tau._protocols import Progress
from tau._recall import (
    SLOT,
    call_log,
    everything,
    history,
    listed,
    search,
    seen,
    text_of,
)
from tau._tool_caller import ToolCaller
from tau._tools import ToolError

MAX_OUTPUT = 10_000
"""The most characters a `code` call answers; the rest is said to be left out."""
_OWN = ("store", "recall")


@dataclass(frozen=True)
class Options:
    """`CodeMode`'s options (`extensions.code`; `/config code`)."""

    seconds: Annotated[float, "how long a script may run, not counting its tool calls"] = 30.0
    state_bytes: Annotated[int, "the most bytes of variables kept from one script to the next"] = (
        1_000_000
    )

    def __post_init__(self) -> None:
        if self.seconds <= 0:
            raise ValueError("code.seconds must be over 0")
        if self.state_bytes < 0:
            raise ValueError("code.state_bytes cannot be negative")


def _found(node: NodeHandle, query: str, scope: str, limit: int) -> list[Any]:
    if scope not in {"history", "session"}:
        raise ValueError(f'scope is "history" or "session", not {scope!r}')
    nodes = history(node.tree, node.id) if scope == "history" else everything(node.tree)
    return search((n for n in nodes if n.id != node.id), query, limit)


class _Slots:
    """`slots` in a script: `slots[id]` is the text of node `id` (a slot, a logged call, or any
    node of the session); `KeyError` if there is no such node."""

    def __init__(self, read: Callable[[int], str]) -> None:
        self._read = read

    def __getitem__(self, key: object) -> str:
        if isinstance(key, Result):
            return self._read(key.node)
        if isinstance(key, bool) or not isinstance(key, int | str):
            raise KeyError(f"a slot is named by its node id, not {type(key).__name__}")
        try:
            return self._read(int(key))
        except ValueError:
            raise KeyError(f"a slot is named by its node id, not {key!r}") from None

    def __repr__(self) -> str:
        return "slots[id]: the text of node id"


class _Session:
    """One `code` call's side of the script: everything the worker thread asks of the loop."""

    def __init__(self, node: NodeHandle, call: ToolCaller, run: Run, progress: Progress) -> None:
        self._node = node
        self._call = call
        self._run = run
        self._progress = progress
        self._loop = asyncio.get_running_loop()
        self._last = node.id
        self.printed: list[str] = []

    def _on_loop[T](self, work: Coroutine[Any, Any, T]) -> T:
        self._run.check()
        future = asyncio.run_coroutine_threadsafe(work, self._loop)
        with self._run.waiting():
            return future.result()

    def _log(self, body: Body) -> int:
        self._last = self._node.append(self._last, body)
        return self._last

    def tool(self, name: str, args_raw: str) -> Result:
        async def called() -> tuple[Outcome, int]:
            outcome = await self._call(name, args_raw)
            return outcome, self._log(call_log(name, args_raw, outcome))

        outcome, logged = self._on_loop(called())
        if isinstance(outcome, Outcome.Ok):
            images = len(outcome.images)
            left_out = f"\n[{images} image(s) not shown: a script reads text]" if images else ""
            return Result(outcome.value + left_out, logged)
        if isinstance(outcome, Outcome.Err):
            raise ToolFailed(outcome.error)
        raise Stopped("the call was aborted")

    def store(self, value: object) -> int:
        """Keep text in a slot and return its node id. The answer of a tool is logged already:
        storing one returns the id of that log."""
        if isinstance(value, Result):
            return value.node
        if not isinstance(value, str):
            raise TypeError(
                f"store keeps text, not {type(value).__name__}: pass a str (json.dumps(x) for data)"
            )

        async def stored() -> int:
            return self._log(Body.Custom(SLOT, value))

        return self._on_loop(stored())

    def recall(self, query: str, scope: str = "history", limit: int = 5) -> list[int]:
        """The ids of the nodes whose text best matches `query`, best first, from the `"history"`
        of this branch or the whole `"session"`."""

        async def found() -> list[int]:
            return [n.id for n in _found(self._node, query, scope, limit)]

        return self._on_loop(found())

    def walk(self, at: object = None) -> list[dict[str, object]]:
        """The conversation as nodes, oldest first: each a dict with `id`, `kind` ("system",
        "user", "assistant", "results", "config", or a custom node's kind), `by` (who wrote it:
        "frontend:NAME", "extension:NAME", "provider", "tools", "core"), `text`, and `calls` (the
        `(tool, arguments)` pairs of a reply that calls tools). With no argument it is this
        cursor's, up to the reply that called this script; `walk(id)` is the walk to any node."""
        if at is not None and (isinstance(at, bool) or not isinstance(at, int | Result)):
            raise TypeError(f"walk takes a node id, not {type(at).__name__}")
        end = self._node.id if at is None else at.node if isinstance(at, Result) else at

        async def walked() -> list[dict[str, object]]:
            try:
                return [seen(n) for n in self._node.tree.walk(end)]
            except NoSuchNode:
                raise KeyError(f"no node {end}") from None

        return self._on_loop(walked())

    def read(self, id: int) -> str:
        async def text() -> str:
            try:
                return text_of(self._node.tree.node(id).body)
            except NoSuchNode:
                raise KeyError(f"no node {id}") from None

        return self._on_loop(text())

    def print(self, *values: object, sep: str = " ", end: str = "\n") -> None:
        text = sep.join(str(v) for v in values) + end
        self.printed.append(text)
        if text.strip():
            self._progress(text.rstrip("\n"))

    def help(self, about: object = None) -> None:
        self.print(inspect.getdoc(about) or repr(about))

    def namespace(self) -> dict[str, object]:
        """What a script starts with, before the last script's state is put back."""
        functions = {
            t.name: tool_function(t, self.tool) for t in self._call.tools if t.name not in _OWN
        }
        given: dict[str, object] = {n: f for n, f in functions.items() if n.isidentifier()}
        given.update(modules())
        given.update(
            tools=functions,
            store=self.store,
            recall=self.recall,
            slots=_Slots(self.read),
            walk=self.walk,
            help=self.help,
            ToolError=ToolFailed,
            parent=parent(self._node.cursor(self._node.cursor_id).labels),
        )
        given["__builtins__"] = {**safe_builtins(), "print": self.print}
        given["__name__"] = NAMESPACE
        return given


def _said(script: Script, ran: Ran, printed: str) -> tuple[str, str | None]:
    """A run as text: what it printed and its value, and the error that ended it if one did."""
    if ran.error is None:
        value = ran.value
        shown = "" if value is None else value if isinstance(value, str) else repr(value)
        return printed + shown, None
    error = ran.error
    if isinstance(error, Stopped):
        return printed, f"stopped: {error}"
    name = "ToolError" if isinstance(error, ToolFailed) else type(error).__name__
    return printed, f"{name}: {error}{script.line_of(error)}"


def _capped(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    more = len(text) - MAX_OUTPUT
    return (
        f"{text[:MAX_OUTPUT]}\n[{more} more characters not shown: keep long text with store() "
        "and read parts of it]"
    )


def _compiled(source: str) -> Script:
    try:
        return Script.of(source)
    except SyntaxError as e:
        where = f"line {e.lineno}: {(e.text or '').strip()}"
        raise ToolError(f"SyntaxError: {e.msg} ({where})") from None


def _define(
    script: Script, namespace: dict[str, object], defined: dict[str, tuple[str, object]]
) -> None:
    """Note in `defined` what the script's `def`s and `class`es bound, of those it got to."""
    for name, text in script.definitions:
        made = namespace.get(name)
        if name in namespace and (name not in defined or defined[name][1] is not made):
            defined[name] = (text, made)


def _answer(said: str, notes: Sequence[str], error: str | None) -> str:
    """The call's answer: what the script said, a line for each thing not kept, and the error
    that ended it, which makes the answer a `ToolError`."""
    noted = [f"[{note}]" for note in notes]
    text = _capped("\n".join(part for part in [said.rstrip("\n"), *noted] if part))
    if error is not None:
        raise ToolError("\n".join(part for part in [text, error] if part))
    return text or "(the script printed nothing and its last line has no value)"


class CodeMode:
    """Gives the model the `store`, `recall` and `code` tools (the module docstring)."""

    name = "code"
    options = Options

    def __init__(self) -> None:
        self.tools = (self.store, self.recall, self.code)
        self._turns: dict[int, tuple[asyncio.Lock, int]] = {}

    async def store(self, node: NodeHandle, text: Annotated[str, "the text to keep"]) -> str:
        """Keep text outside the conversation and get the id of the node that holds it. It is
        not shown to you again; read it back in `code` with `slots[id]`, or find it with
        `recall`."""
        return f"node {node.append(node.id, Body.Custom(SLOT, text))}"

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
        """Search earlier messages, tool results and stored text by keyword. Answers the best
        matches, one per line, as `node ID (kind): excerpt`; read one in full in `code` with
        `slots[ID]`."""
        found = _found(node, query, scope, limit)
        return listed(found, query) if found else "nothing found"

    async def code(
        self,
        node: NodeHandle,
        call: ToolCaller,
        progress: Progress,
        source: Annotated[str, "the Python script to run"],
    ) -> str:
        """Run a Python script that calls your tools, and get back what it prints and the value
        of its last expression. Every other tool you have is a function with the same name and
        arguments, returning the tool's text: `out = bash("ls -la")`; an error raises `ToolError`.
        `store(text)` keeps text and returns its node id, `slots[id]` reads a node's text, and
        `recall(query)` returns the ids of matching nodes. `walk()` is the conversation so far,
        a list of dicts with id, kind ("user", "assistant", "results", ...), by and text.
        `help(bash)` or `help(walk)` describes one.
        `parent` is the cursor that started you as a job or sub-agent, or None.
        Variables, functions and classes stay for your next script. Only collections,
        functools, itertools, json, math, re and textwrap can be imported, and there are no
        files or network except through the tools."""
        lock, waiting = self._turns.get(node.id, (asyncio.Lock(), 0))
        self._turns[node.id] = (lock, waiting + 1)
        try:
            async with lock:  # two scripts of one batch run in turn: the second has the first's
                return await self._script(node, call, progress, source)
        finally:
            lock, waiting = self._turns[node.id]
            if waiting == 1:
                del self._turns[node.id]
            else:
                self._turns[node.id] = (lock, waiting - 1)

    async def _script(
        self, node: NodeHandle, call: ToolCaller, progress: Progress, source: str
    ) -> str:
        script = _compiled(source)
        options = node.options()
        run = Run(options.seconds)
        session = _Session(node, call, run, progress)
        given = session.namespace()
        namespace = dict(given)
        defined: dict[str, tuple[str, object]] = {}
        before = latest(node.tree, node.id)
        notes = [] if before is None else restore(before, namespace, defined)
        try:
            ran = await asyncio.to_thread(run.execute, script, namespace)
        except asyncio.CancelledError:
            run.stop()
            raise
        _define(script, namespace, defined)
        state, lost = save(namespace, given, defined, options.state_bytes)
        if not (state.empty and (before is None or before.empty)):
            node.append(node.id, state.body())
        said, error = _said(script, ran, "".join(session.printed))
        return _answer(said, [*notes, *lost], error)
