"""`CodeMode`: the built-in extension that lets the model write a script over its tools (D35).

Two tools:

- `store(text)` keeps text in a **slot**, a `Custom` node beside the reply that made the call,
  and answers its node id. A slot is never sent to the model; it is read back by id.
- `code(source)` runs a Python script (`tau._code_run`). In it every other tool the step was
  offered is a function of the same name and arguments, called through that tool's hooks
  (`ToolCaller`), so `permissions` and every other guard judge a script's calls as they judge
  the model's. `store` and `slots` are Python's own there: `store(value)` answers an `int`,
  `slots[id]` a node's text, `walk()` the conversation as a list of nodes. Where the `recall`
  tool is offered (`tau._recall.Recall`), `recall(...)` answers a list of node ids, not the
  tool's text. `parent` is the number of the cursor that started this one (`tau._parents`),
  `None` if none did. `code` is among the functions, for the background only
  (`code(source, background=True)`, with `Jobs`): a script does not run a script within itself.

What a script does is logged beside the reply that called `code`, never on the walk: one
`code_call` node per tool call, in order, each under the last; the slots it stores, in the same
line; and one `code_state` node (`tau._code_state`) with what it leaves for the next script. The
call itself answers as any tool does: what the script printed, then the value of its last
expression.

Off until turned on (`tau ext enable code`): it runs the model's code in the driver's process.
"""

import ast
import asyncio
import contextvars
import inspect
import json
import types
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass
from typing import Annotated, Any

from tau._code_hooks import hook_source, hooks_body, hooks_on, new_messages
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
from tau._core import Author, Body, Draft, ItemData, NoSuchNode, Outcome, Part, Stop
from tau._handles import Cursor, NodeHandle, Subject
from tau._parents import CODE_READS, parent, reads, unsigned
from tau._protocols import Progress
from tau._recall import (
    SLOT,
    author_name,
    call_log,
    ids,
    seen,
    text_of,
)
from tau._tool_caller import ToolCaller
from tau._tools import ToolError

MAX_OUTPUT = 10_000
"""The most characters a `code` call answers; the rest is said to be left out."""
_OWN = ("store",)
CAN_READ = "job_can_read"
"""The script variable that says whether what this job starts reports to it."""
RECEIVED = "code_received"
"""The kind of the `Custom` node that logs a message a script took with `receive()`."""
_WITHIN: contextvars.ContextVar[bool] = contextvars.ContextVar("code_within", default=False)
_NOT_IDENTIFIER = "not a Python identifier"
NOTHING = "(the script printed nothing and its last line has no value)"
"""What a `code` call answers for a script that said nothing."""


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


class _Tools(dict[str, Callable[..., object]]):
    """`tools` in a script: every tool as a function, by `tools["name"]` for any name and by
    `tools.name` for an identifier. A tool whose name a script already has for something else
    (a helper, a module, a builtin) is reachable only here."""

    def __getattr__(self, name: str) -> Callable[..., object]:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(f"no tool {name!r}: `tools` has {', '.join(self)}") from None

    def __repr__(self) -> str:
        return f"tools: {', '.join(self)}"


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
        self.names: dict[str, object] = {}
        self._hooks = list(hooks_on(node.tree, node.id))
        self._reads = reads(node.tree, node.id)
        self._early: list[dict[str, object]] = []
        self.shadowed: dict[str, str] = {}
        """The tools a script cannot call by bare name, each with why (set by `namespace()`)."""

    def _on_loop[T](self, work: Coroutine[Any, Any, T]) -> T:
        self._run.check()
        future = asyncio.run_coroutine_threadsafe(work, self._loop)
        with self._run.waiting():
            return future.result()

    def _log(self, body: Body) -> int:
        self._last = self._node.append(self._last, body)
        return self._last

    def noted(self) -> None:
        """Write down the script's `job_can_read`, if it changed: what this cursor starts from
        now on reports to it (true) or to its parent."""
        wanted = self.names.get(CAN_READ) is True
        if wanted != self._reads:
            self._reads = wanted
            self._node.append(self._node.id, Body.Custom(CODE_READS, json.dumps(wanted)))

    def receive(self) -> list[dict[str, object]]:
        """The messages sent to this cursor that it has not taken yet, oldest first, each a
        dict with `text`, `sender` and `by` as `messages` has them. They are removed: a
        message is received once. In a job's own script the first call also gives what
        reached the job before it began. For a script that keeps running and must hear: call it in
        the loop. What a background script never receives goes to its parent when it ends."""

        async def taken() -> list[dict[str, object]]:
            found = self._early
            self._early = []
            for item in self._node.cursor(self._node.cursor_id).items:
                data = item.data
                if not isinstance(data, ItemData.Input):
                    continue
                signed_by = isinstance(data.by, Author.Extension)
                sender, text = unsigned(data.text) if signed_by else (None, data.text)
                self._node.remove_item(item.id)
                self._log(Body.Custom(RECEIVED, data.text))
                found.append({"text": text, "sender": sender, "by": author_name(data.by)})
            return found

        return self._on_loop(taken())

    def tool(self, name: str, args_raw: str) -> Result:
        async def called() -> tuple[Outcome, int]:
            self.noted()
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

    def _named(self, hook: object) -> str:
        name = getattr(hook, "__name__", None)
        if not isinstance(hook, types.FunctionType) or self.names.get(name or "") is not hook:
            raise TypeError(
                "a hook is a function this script or an earlier one defined with def, "
                "at the top level"
            )
        return hook.__name__

    def _installed(self, names: list[str]) -> None:
        async def written() -> None:
            self._node.append(self._node.id, hooks_body(names))

        self._on_loop(written())
        self._hooks = names

    def pre_sample(self, hook: Any) -> Any:
        """Install `hook(messages)` on this cursor: from now on, when new messages arrive, it
        runs as a script in place of the model, with `messages` the new ones (as `walk()` gives
        them; `m["sender"]` says who sent one). What it returns is the reply; on a cursor with a
        model, returning None lets the model answer. Returns `hook`, so it is a decorator too.
        `unhook(hook)` removes it. In a background script it makes the job a bot: it stays,
        handling what is sent to it, until its last hook is removed."""
        name = self._named(hook)
        if name not in self._hooks:
            self._installed([*self._hooks, name])
        self.names[CAN_READ] = True
        return hook

    def unhook(self, hook: Any) -> None:
        """Remove a hook `pre_sample` installed. A background job with none left is over when
        this script returns: what the script returns is its result."""
        name = self._named(hook)
        if name not in self._hooks:
            raise ValueError(
                f"{name} is not a hook (installed: {', '.join(self._hooks) or 'none'})"
            )
        self._installed([n for n in self._hooks if n != name])

    def read(self, id: int) -> str:
        async def text() -> str:
            try:
                return text_of(self._node.tree.node(id).body)
            except NoSuchNode:
                raise KeyError(f"no node {id}") from None

        return self._on_loop(text())

    def print(self, *values: object, sep: str = " ", end: str = "\n", flush: bool = False) -> None:
        """Python's `print`, into the call's answer; `flush` is accepted and changes nothing."""
        text = sep.join(str(v) for v in values) + end
        self.printed.append(text)
        if text.strip():
            self._progress(text.rstrip("\n"))

    def help(self, about: object = None) -> None:
        self.print(inspect.getdoc(about) or repr(about))

    def namespace(self) -> dict[str, object]:
        """What a script starts with, before the last script's state is put back."""
        functions = _Tools(
            (t.name, tool_function(t, self.tool)) for t in self._call.tools if t.name not in _OWN
        )
        arrived = new_messages(self._node.tree.walk(self._node.id)[:-1])
        told = [m for m in arrived if m["sender"] is not None or m["by"] != "extension:jobs"]
        if len(told) < len(arrived):  # a job's own script: the rest is what makes it start
            self._early = [{k: m[k] for k in ("text", "sender", "by")} for m in told]
        helpers: dict[str, object] = dict(
            tools=functions,
            store=self.store,
            slots=_Slots(self.read),
            walk=self.walk,
            messages=arrived,
            pre_sample=self.pre_sample,
            receive=self.receive,
            unhook=self.unhook,
            help=self.help,
            ToolError=ToolFailed,
            parent=parent(self._node.cursor(self._node.cursor_id).labels),
        )
        found = modules()
        shown = {**safe_builtins(), "print": self.print}
        self.shadowed = _shadowed(functions, found, helpers, shown)
        given: dict[str, object] = {n: f for n, f in functions.items() if n not in self.shadowed}
        given.update(found)
        if (recall := functions.get("recall")) is not None:
            given["recall"] = _recalls(recall)
        given.update(helpers)
        given["__builtins__"] = shown
        given["__name__"] = NAMESPACE
        return given


def _shadowed(
    functions: dict[str, Callable[..., object]],
    found: dict[str, object],
    helpers: dict[str, object],
    shown: dict[str, object],
) -> dict[str, str]:
    """The tools a script cannot call by bare name, each with the reason. The reasons are the
    dicts the namespace is built from (modules, helpers, and the script's `__builtins__`), so
    this cannot drift from it. `recall` is not one (the script's `recall` wraps the tool, D38)
    and nor is `store` (CodeMode's own tool, left out of `tools`: the script's `store` is that
    same operation)."""
    reasons = (
        ("a module", found),
        ("a helper", helpers),
        ("a builtin", shown),
        ("a helper", dict.fromkeys((CAN_READ, "__name__"))),
    )
    out: dict[str, str] = {}
    for name in functions:
        if not name.isidentifier():
            out[name] = _NOT_IDENTIFIER
        elif name != "recall":
            for kind, names in reasons:
                if name in names:
                    out[name] = f"shadowed by {kind} of that name"
                    break
    return out


def _rebound(tree: ast.AST) -> set[str]:
    """Every name the script binds anywhere (assignment, loop and `with` targets, `def`, `class`,
    parameters, imports, `except ... as`, `del`, walrus, comprehension variables)."""
    names: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store | ast.Del):
            names.add(n.id)
        elif isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(n.name)
        elif isinstance(n, ast.arg):
            names.add(n.arg)
        elif isinstance(n, ast.alias):
            names.add((n.asname or n.name).split(".")[0])
        elif isinstance(n, ast.ExceptHandler) and n.name:
            names.add(n.name)
    return names


def _misuses(source: str, shadowed: dict[str, str]) -> list[str]:
    """A note for each bare name the script reads that is a helper, module or builtin and also
    the name of a tool, in the order first read. Reading `tools.walk` or `tools["walk"]` is not a
    bare name. A name the script binds anywhere is skipped (scopes are not told apart, so a
    rebinding in one function hides a use in another). A script that does not parse says
    nothing: running it reports its `SyntaxError`."""
    ours = {n for n, why in shadowed.items() if n.isidentifier() and why != _NOT_IDENTIFIER}
    if not ours:
        return []
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    skip = _rebound(tree)
    reads = sorted(
        (n.lineno, n.col_offset, n.id)
        for n in ast.walk(tree)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in ours - skip
    )
    notes: dict[str, str] = {}
    for _, _, name in reads:
        kind = shadowed[name].removeprefix("shadowed by a ").removesuffix(" of that name")
        notes.setdefault(
            name,
            f"note: `{name}` here is the script's {kind}; the tool named {name} is tools.{name}",
        )
    return list(notes.values())


def _notice(shadowed: dict[str, str]) -> str:
    """What the first `code` call of a cursor says about the tools it cannot call by name."""
    listed = "; ".join(f"{n!r} ({why})" for n, why in shadowed.items())
    return (
        "these tools are reachable only as tools[name] (tools.name for an identifier), because "
        f"the bare name is something else in a script: {listed}"
    )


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
        text = (e.text or "").strip()
        where = f"line {e.lineno}: {text}" if text else f"line {e.lineno}"
        hint = (
            ": a script is not a function; end it with the value as its last line"
            if "'return' outside function" in e.msg
            else ""
        )
        raise ToolError(f"SyntaxError: {e.msg}{hint} ({where})") from None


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
    return text or NOTHING


def _recalls(tool: Callable[..., str]) -> Callable[..., list[int]]:
    """A script's `recall`: the `recall` tool's call, answering the ids of what it found."""

    def recall(query: str, scope: str = "history", limit: int = 5) -> list[int]:
        """The ids of the nodes whose text best matches `query`, best first, from the `"history"`
        of this branch or the whole `"session"`; read one with `slots[id]`."""
        return ids(tool(query=query, scope=scope, limit=limit))

    return recall


class CodeMode:
    """Gives the model the `store` and `code` tools (the module docstring)."""

    name = "code"
    options = Options

    def __init__(self) -> None:
        self.tools = (self.store, self.code)
        self._turns: dict[int, tuple[asyncio.Lock, int]] = {}
        self._told: set[tuple[int, tuple[str, ...]]] = set()

    async def pre_sample(self, cursor: Cursor, subject: Subject) -> str | None:
        """Answer a sample on a cursor with hooks (`tau._code_hooks`): new input with a `code`
        call of them, and what that call answered with a reply of that text."""
        walk = cursor.walk()
        last = walk[-1]
        hooks = hooks_on(cursor.tree, last.id)
        own = Author.Extension(self.name)
        if hooks and new_messages(walk):
            call = Part.Call(f"hook{last.id}", "code", json.dumps({"source": hook_source(hooks)}))
            subject.draft = Draft(Body.Assistant([call], Stop.Tools), [], own)
        elif isinstance(last.body, Body.Results) and walk[-2].by == own:
            outcome = last.body.outcomes[0][1]
            if isinstance(outcome, Outcome.Ok) and outcome.value != NOTHING:
                subject.draft = Draft(Body.Assistant([Part.Text(outcome.value)], Stop.End), [], own)
        return None

    async def store(self, node: NodeHandle, text: Annotated[str, "the text to keep"]) -> str:
        """Keep text outside the conversation and get the id of the node that holds it. It is
        not shown to you again; read it back in `code` with `slots[id]`."""
        return f"node {node.append(node.id, Body.Custom(SLOT, text))}"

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
        `store(text)` keeps text and returns its node id, and `slots[id]` reads a node's text.
        If you have the `recall` tool, `recall(query)` returns the ids of matching nodes, not
        text. `walk()` is the conversation so far,
        a list of dicts with id, kind ("user", "assistant", "results", ...), by and text.
        `pre_sample(f)` makes your function f(messages) answer this cursor's next messages in
        place of the model. In a background script, `receive()` returns the messages sent to
        it, and `job_can_read = True` makes what it starts report to it, not to your parent.
        `help(bash)`, `help(walk)` or `help(pre_sample)` describes one.
        `parent` is the cursor that started you as a job or sub-agent, or None.
        Variables, functions and classes stay for your next script. Only collections,
        functools, itertools, json, math, re and textwrap can be imported, and there are no
        files or network except through the tools. Every tool is also `tools.name` (or
        `tools["name"]`, for names that are not identifiers). A tool whose name a script has for
        something else (a module, `print` or another builtin, `tools`, `store`, `slots`, `walk`,
        `messages`, `pre_sample`, `receive`, `unhook`, `help`, `ToolError`, `parent`,
        `job_can_read`) is reachable only that way; the first `code` call says which, and each
        script that reads such a name bare is told it got the script's, not the tool."""
        if _WITHIN.get():
            raise ToolError(
                "a script runs another script only in the background: code(source, background=True)"
            )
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
        session.names = namespace
        defined: dict[str, tuple[str, object]] = {}
        before = latest(node.tree, node.id)
        notes = [] if before is None else restore(before, namespace, defined)
        told = (node.cursor_id, tuple(session.shadowed))
        if session.shadowed and told not in self._told:  # once for a cursor, not on every call
            self._told.add(told)
            notes.append(_notice(session.shadowed))
        notes.extend(_misuses(source, session.shadowed))
        namespace[CAN_READ] = reads(node.tree, node.id)
        _WITHIN.set(True)  # the thread, and each call it makes, start from this context
        try:
            ran = await asyncio.to_thread(run.execute, script, namespace)
        except asyncio.CancelledError:
            run.stop()
            raise
        await asyncio.to_thread(session.noted)
        namespace.pop(CAN_READ, None)
        _define(script, namespace, defined)
        state, lost = save(namespace, given, defined, options.state_bytes)
        if not (state.empty and (before is None or before.empty)):
            node.append(node.id, state.body())
        said, error = _said(script, ran, "".join(session.printed))
        return _answer(said, [*notes, *lost], error)
