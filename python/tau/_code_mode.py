"""`CodeMode`: the built-in extension that lets the model write a script over its tools (D35).

Two tools:

- `store(text)` keeps text in a **slot**, a `Custom` node beside the reply that made the call,
  and answers its node id. A slot is never sent to the model; it is read back by id.
- `code(source)` runs a Python script (`tau._code_run`). In it every other tool the step was
  offered is a function of the same name and arguments, called through that tool's hooks
  (`ToolCaller`), so `permissions` and every other guard judge a script's calls as they judge
  the model's. `store` and `slots` are Python's own there: `store(text)` answers an `int`,
  `slots[id]` a node's text, `walk()` the conversation as a list of nodes. Where the `recall`
  tool is offered (`tau._recall.Recall`), `recall(...)` answers a list of node ids, not the
  tool's text. `parent` is the number of the cursor that started this one (`tau._parents`),
  `None` if none did. `code` is among the functions, for the background only
  (`code(source, background=True)`, with `Jobs`): a script does not run a script within itself.

What a script does is logged beside the reply that called `code`, never on the walk: one
`code_call` node per tool call, in order, each under the last; the slots it stores, in the same
line; and one `code_state` node (`tau._code_state`) with what it leaves for the next script, if
that differs from what it started with (the next script finds that where it was). The call
itself answers as any tool does: what the script printed, then the value of its last expression.

A script's hooks (`pre_sample(f)`, `tau._code_hooks`) are recorded when it ends, naming the
`code_state` it left. A `code` call that `pre_sample` drafted to run them (a **firing**) runs each
hook group from its own state, and writes what changed under the cursor's reference, never on
the line.

Off until turned on (`tau ext enable code`): it runs the model's code in the driver's process.
"""

import ast
import asyncio
import contextvars
import inspect
import json
import types
from collections.abc import Collection, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, ClassVar

from tau._code_bot import RESTART, BotFailed, bot_helper, bots
from tau._code_hooks import (
    HOOK_CALL,
    Group,
    calls_of,
    definition_end,
    extend,
    groups_on,
    hook_source,
    hooks_body,
    new_messages,
)
from tau._code_names import Tools, misuses, name_hint, notice, shadowed, wait_hint
from tau._code_run import (
    OutOfTime,
    Ran,
    Run,
    Script,
    Stopped,
    ToolFailed,
    modules,
    safe_builtins,
    tool_function,
)
from tau._code_state import (
    NAMESPACE,
    Result,
    Slots,
    State,
    latest,
    local_function,
    restore,
    save,
)
from tau._core import Author, Body, Draft, ItemData, NoSuchNode, Outcome, Part, Stop
from tau._handles import Cursor, NodeHandle, Subject, TreeHandle
from tau._parents import CODE_READS, is_job, parent, reads, unsigned, values_of
from tau._protocols import CallDraft, Progress
from tau._recall import SLOT, author_name, call_log, script_recall, seen, text_of
from tau._tool_caller import ToolCaller
from tau._tools import ToolError
from tau._value_nodes import value_child

MAX_OUTPUT = 10_000
"""The most characters a `code` call answers; the rest is said to be left out."""
_OWN = ("store",)
CAN_READ = "job_can_read"
"""The script variable that says whether what this job starts reports to it."""
RECEIVED = "code_received"
"""The kind of the `Custom` node that logs a message a script took with `receive()`."""
_WITHIN: contextvars.ContextVar[bool] = contextvars.ContextVar("code_within", default=False)
NOTHING = "(the script printed nothing and its last line has no value)"
"""What a `code` call answers for a script that said nothing."""
TURN_ORDER = -1000
"""The order of `CodeMode`'s `pre_tool` hook, where a `code` call waits for its turn: before
every other hook, so the calls of a reply reach it in the order the reply lists them."""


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


@dataclass
class _Held:
    """A hook group while a `code` call may change it: its `hooks`, the id of its `state` node,
    the group it was when the call began (`None` for the one the call installs), and its reach."""

    hooks: list[str]
    state: int
    original: Group | None
    reach: tuple[str, ...] | None


class _Session:
    """One `code` call's side of the script: everything the worker thread asks of the loop."""

    def __init__(self, node: NodeHandle, call: ToolCaller, run: Run, progress: Progress) -> None:
        self.node = node
        self._given = self._call = call
        self.run = run
        self._progress = progress
        self._loop = asyncio.get_running_loop()
        self._last = node.id
        self.printed: list[str] = []
        self.names: dict[str, object] = {}
        self.script: Script | None = None
        self.defined: dict[str, tuple[str, object]] = {}
        values = values_of(node, node.cursor_id)
        self.installed = groups_on(values)
        self.groups = [_Held(list(g.hooks), g.state, g, g.reach) for g in self.installed]
        self.target = _Held([], -1, None, call.reach)  # what it installs reaches what it does
        self._reads = reads(values)
        self._early: list[dict[str, object]] = []
        self.shadowed: dict[str, str] = {}
        """The tools a script cannot call by bare name, each with why (set by `namespace()`)."""

    def enter(self, names: dict[str, object], script: Script, target: "_Held") -> None:
        """Run `script` in `names` next, with `target` the group `pre_sample` installs into:
        what `pre_sample` and `unhook` check a hook against."""
        self.names = names
        self.script = script
        self.defined = {}
        self.target = target

    def reaching(self, held: "_Held") -> None:
        """What runs next is the group `held`'s: it calls only what that reaches (D37 §2,
        proposed)."""
        self._call = self._given if held.reach is None else self._given.within(held.reach)

    def _on_loop[T](self, work: Coroutine[Any, Any, T]) -> T:
        try:
            self.run.check()
        except BaseException:
            work.close()  # a stopped script's call never starts: close it, or Python warns
            raise
        future = asyncio.run_coroutine_threadsafe(work, self._loop)
        with self.run.waiting():
            return future.result()

    def _log(self, body: Body) -> int:
        self._last = self.node.append(self._last, body)
        return self._last

    def noted(self) -> None:
        """Write down the script's `job_can_read`, if it changed: what this cursor starts from
        now on reports to it (true) or to its parent."""
        wanted = self.names.get(CAN_READ) is True
        if wanted != self._reads:
            self._reads = wanted
            extend(
                self.node,
                self.node.cursor_id,
                Body.Custom(CODE_READS, json.dumps(wanted)),
                value=True,
            )

    def receive(self) -> list[dict[str, object]]:
        """The messages sent to this cursor and not yet taken, oldest first, each a dict with
        `text`, `sender` and `by` as in `messages`, or `[]` at once: it never waits (to wait,
        `sleep(seconds)` between calls, or `Bot(on_message=...)` in a background script). Each
        is received once; a job's script's first call also gives what reached the job before it
        began. What a background script never receives goes to its parent when it ends."""

        async def taken() -> list[dict[str, object]]:
            found = self._early
            self._early = []
            for item in self.node.cursor(self.node.cursor_id).items:
                data = item.data
                if not isinstance(data, ItemData.Input):
                    continue
                signed_by = isinstance(data.by, Author.Extension)
                sender, text = unsigned(data.text) if signed_by else (None, data.text)
                self.node.remove_item(item.id)
                self._log(Body.Custom(RECEIVED, data.text))
                found.append({"text": text, "sender": sender, "by": author_name(data.by)})
            return found

        return self._on_loop(taken())

    def drop(self, senders: Collection[str], text: str) -> None:
        """Remove the messages pending on this cursor that one of `senders` sent saying `text`."""

        async def dropped() -> None:
            for item in self.node.cursor(self.node.cursor_id).items:
                data = item.data
                if isinstance(data, ItemData.Input) and isinstance(data.by, Author.Extension):
                    sender, said = unsigned(data.text)
                    if sender in senders and said == text:
                        self.node.remove_item(item.id)

        self._on_loop(dropped())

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

    def registered(self) -> tuple[str, ...]:
        """The names of every tool of the session, reached or not."""
        return self.node.tools()

    def store(self, text: object) -> int:
        """Keep text in a slot and return its node id. The answer of a tool is logged already:
        storing one returns the id of that log."""
        if isinstance(text, Result):
            return text.node
        if not isinstance(text, str):
            raise TypeError(
                f"store keeps text, not {type(text).__name__}: pass a str (json.dumps(x) for data)"
            )

        async def stored() -> int:
            return self._log(Body.Custom(SLOT, text))

        return self._on_loop(stored())

    def walk(self, id: object = None) -> list[dict[str, object]]:
        """The conversation as nodes, oldest first: each a dict with `id`, `kind` ("system",
        "user", "assistant", "results", "config", or a custom node's kind), `by` (who wrote it:
        "frontend:NAME", "extension:NAME", "provider", "tools", "core"), `text`, and `calls` (the
        `(tool, arguments)` pairs of a reply that calls tools). With no argument it is this
        cursor's, up to the reply that called this script; `walk(id)` is the walk to any node."""
        if id is not None and (isinstance(id, bool) or not isinstance(id, int | Result)):
            raise TypeError(f"walk takes a node id, not {type(id).__name__}")
        end = self.node.id if id is None else id.node if isinstance(id, Result) else id

        async def walked() -> list[dict[str, object]]:
            try:
                return [seen(n) for n in self.node.tree.walk(end)]
            except NoSuchNode:
                raise KeyError(f"no node {end}") from None

        return self._on_loop(walked())

    def named(self, hook: object) -> str:
        """The name of `hook`, a function a script defined with a top-level `def`: bound to its
        name, or being decorated (`@pre_sample`), so not yet bound."""
        name = getattr(hook, "__name__", None)
        if isinstance(hook, types.FunctionType) and name is not None:
            if self.script is not None:
                _define(self.script, self.names, self.defined)
            found = self.defined.get(name)
            if found is not None and found[1] is hook and self.names.get(name) is hook:
                return name
            if self._decorating(hook, name):
                return name
            if (local := local_function(hook)) is not None:
                raise TypeError(
                    f"a hook is a top-level def, not {local}, which is not kept: write "
                    "def name(messages): at the top level, reading the script's variables"
                )
        raise TypeError(
            "a hook is a function this script or an earlier one defined with def, at the top level"
        )

    def _decorating(self, hook: types.FunctionType, name: str) -> bool:
        """Whether `hook` is a top-level `def` of this script that a decorator is given before
        its name is bound; if so, it is noted as defined, so its state keeps it."""
        source = dict(self.script.definitions).get(name) if self.script is not None else None
        if source is None or hook.__globals__ is not self.names or hook.__qualname__ != name:
            return False
        self.defined[name] = (_undecorated(source), hook)
        return True

    def hooks(self) -> list[str]:
        """The hooks installed now, in the order they run."""
        return [name for held in self.groups for name in held.hooks]

    def pre_sample(self, hook: Any) -> Any:
        """Install `hook(messages)` on this cursor: from now on, when new messages arrive, it
        runs as a script in place of the model, with `messages` the new ones (as `walk()` gives
        them; `m["sender"]` names the job or cursor that sent one, such as `job:0:1` or `cursor 2`,
        and is None for a person's message). What it returns is the reply; on a cursor with a
        model, returning None lets the model answer. Returns `hook`, so `@pre_sample` on a `def`
        works too. `unhook(hook)` removes it. In a background script it makes the job a bot: it
        stays, handling what is sent to it, until its last hook is removed.

        The hooks one script installs share the variables it leaves when it ends, and nothing
        after: what later scripts do does not reach them, and what they change is not seen by
        later scripts. Installed when the script ends: a script that fails installs nothing.
        Called by a hook, it installs `hook` beside it, sharing its variables. `TypeError` for a
        hook that cannot be called with one argument, as it will be."""
        name = self.named(hook)
        signature = inspect.signature(hook)
        try:
            signature.bind(None)
        except TypeError:
            raise TypeError(
                f"a hook is called with one argument, the new messages: def {name}(messages), "
                f"not {name}{signature}"
            ) from None
        self.install(name)
        return hook

    def install(self, name: str) -> None:
        """Install the hook `name`, a function the script defines, in this call's group; this
        cursor reads from now on (`job_can_read`)."""
        if name not in self.target.hooks:
            self.remove(name)
            self.target.hooks.append(name)
        self.names[CAN_READ] = True

    def remove(self, name: str) -> None:
        """Remove the hook `name` wherever it is installed."""
        for held in self.groups:
            if name in held.hooks:
                held.hooks.remove(name)

    def unhook(self, hook: Any) -> None:
        """Remove a hook `pre_sample` installed, wherever it was installed; define a function of
        its name to name one this script cannot see. A background job with none left is over when
        this script returns: what the script returns is its result. Removed when the script ends:
        a script that fails removes nothing."""
        name = self.named(hook)
        if name not in self.hooks():
            installed = ", ".join(self.hooks()) or "none"
            raise ValueError(f"{name} is not a hook (installed: {installed})")
        self.remove(name)

    def result(self, new_state: int | None, failed: bool) -> tuple[Group, ...]:
        """The hook groups once this call is over: `new_state` is the state node of the group it
        installs, if it installs one. A call that `failed` changes no hook, only states."""
        if failed:
            return tuple(Group(o.hooks, g.state, o.reach) for g in self.groups if (o := g.original))
        return tuple(
            Group(
                tuple(g.hooks), g.state if new_state is None or g.original else new_state, g.reach
            )
            for g in self.groups
            if g.hooks
        )

    def read(self, id: int) -> str:
        async def text() -> str:
            try:
                return text_of(self.node.tree.node(id).body)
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
        functions = Tools(
            (t.name, tool_function(t, self.tool)) for t in self._call.tools if t.name not in _OWN
        )
        arrived = new_messages(self.node.tree.walk(self.node.id)[:-1])
        told = [m for m in arrived if m["sender"] is not None or m["by"] != "extension:jobs"]
        if len(told) < len(arrived):  # a job's own script: the rest is what makes it start
            self._early = [{k: m[k] for k in ("text", "sender", "by")} for m in told]
        helpers: dict[str, object] = dict(
            tools=functions,
            store=self.store,
            slots=Slots(self.read),
            walk=self.walk,
            messages=arrived,
            pre_sample=self.pre_sample,
            receive=self.receive,
            unhook=self.unhook,
            Bot=bot_helper(self, self.node),
            help=self.help,
            ToolError=ToolFailed,
            parent=parent(self.node.cursor(self.node.cursor_id).labels),
        )
        found = modules()
        shown = {**safe_builtins(), "print": self.print}
        reserved: dict[str, object] = {CAN_READ: None, "__name__": None}
        kinds = (("a module", found), ("a helper", helpers), ("a builtin", shown))
        self.shadowed = shadowed(functions, (*kinds, ("a helper", reserved)))
        given: dict[str, object] = {n: f for n, f in functions.items() if n not in self.shadowed}
        given.update(found)
        if (recall := functions.get("recall")) is not None:
            given["recall"] = script_recall(recall)
        given.update(helpers)
        given["__builtins__"] = shown
        given["__name__"] = NAMESPACE
        return given


def _undecorated(source: str) -> str:
    """The source of a top-level `def` without its `@pre_sample`: what is kept to define it again,
    so defining it again installs nothing."""
    tree = ast.parse(source)
    made = tree.body[0]
    assert isinstance(made, ast.FunctionDef | ast.AsyncFunctionDef)
    kept = [
        d for d in made.decorator_list if not (isinstance(d, ast.Name) and d.id == "pre_sample")
    ]
    if not kept:
        return "\n".join(source.splitlines()[made.lineno - 1 :])
    made.decorator_list = kept
    return ast.unparse(made)


def _said(
    script: Script, ran: Ran, printed: str, tools: Collection[str], registered: Collection[str]
) -> tuple[str, str | None]:
    """A run as text: what it printed and its value, and the error that ended it if one did,
    with a hint for a `NameError` that has one (`name_hint`, over the script's `tools` and the
    session's, `registered`)."""
    if ran.error is None:
        value = ran.value
        shown = "" if value is None else value if isinstance(value, str) else repr(value)
        return printed + shown, None
    error = ran.error
    if isinstance(error, Stopped):
        told = wait_hint(script.lines, tools) if isinstance(error, OutOfTime) else ""
        return printed, f"stopped: {error}{told}"
    if isinstance(error, BotFailed):  # it says where: the firing's own line would not
        return printed, str(error)
    name = "ToolError" if isinstance(error, ToolFailed) else type(error).__name__
    hint = name_hint(error, tools, registered)
    return printed, f"{name}: {error}{hint}{script.line_of(error)}"


def _tools(given: Mapping[str, object]) -> Collection[str]:
    """The names of the tools in a namespace `_Session.namespace` made."""
    tools = given["tools"]
    assert isinstance(tools, Tools)
    return tools.keys()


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


def _code_calls(batch: NodeHandle) -> tuple[str, ...]:
    """The ids of the `code` calls of the reply `batch` is, in the order the reply lists them."""
    body = batch.node.body
    if not isinstance(body, Body.Assistant):
        return ()
    return tuple(p.id for p in body.parts if isinstance(p, Part.Call) and p.tool == "code")


@dataclass
class _Turns:
    """The turns of one reply's `code` calls: their ids in the reply's order, and for each that
    has reached `CodeMode.pre_tool`, an event set when its turn is over."""

    order: tuple[str, ...]
    over: dict[str, asyncio.Event] = field(default_factory=lambda: {})


class CodeMode:
    """Gives the model the `store` and `code` tools (the module docstring)."""

    name = "code"
    options = Options
    order: ClassVar[Mapping[str, int]] = {"pre_tool": TURN_ORDER}
    """`pre_tool` first: a `code` call waits for its turn before anything else judges it."""

    def __init__(self) -> None:
        self.tools = (self.store, self.code)
        self._turns: dict[int, _Turns] = {}
        self._told: set[tuple[int, tuple[str, ...]]] = set()

    async def start(self, tree: TreeHandle) -> None:
        """Tell each bot `Bot` made that the session started again: a restart cut its timer's
        call off, and its hook starts a new timer (`tau._code_bot`)."""
        for cursor in bots(tree):
            tree.send(cursor, RESTART)

    async def pre_tool(self, node: NodeHandle, call: CallDraft) -> str | None:
        """Wait for this `code` call's turn (D35 section 4): the `code` calls of one reply run
        one at a time, in the order the reply lists them, each from the state the one before it
        left. A background one takes its turn to start (`Jobs` fixes the state it starts from
        then), and the next goes on while it runs. A turn is over at the call's `pre_result`, or
        when the call ends any other way. Calls within a script, and other tools, do not wait."""
        if call.tool != "code" or call.id not in (order := _code_calls(node)):
            return None
        turns = self._turns.setdefault(node.id, _Turns(order))
        index = order.index(call.id)
        if any(order.index(c) > index for c in turns.over):
            return (
                f"code call {call.id} reached code mode after a later code call of its reply, so "
                "the reply's order cannot be kept: an extension's pre_tool hook runs before code "
                f"mode's (order {TURN_ORDER}); give that hook a higher order"
            )
        over = asyncio.Event()
        turns.over[call.id] = over
        task = asyncio.current_task()
        if task is not None:  # a call that ends without its pre_result ends its turn too
            batch = node.id
            task.add_done_callback(lambda _: self._over(batch, over))
        for earlier in [turns.over[c] for c in order[:index] if c in turns.over]:
            await earlier.wait()
        return None

    async def pre_result(self, node: NodeHandle, call: CallDraft) -> str | None:
        """End this `code` call's turn: the next `code` call of its reply may run."""
        turns = self._turns.get(node.id)
        over = None if turns is None else turns.over.get(call.id)
        if over is not None:
            self._over(node.id, over)
        return None

    def _over(self, batch: int, over: asyncio.Event) -> None:
        over.set()
        turns = self._turns.get(batch)
        if turns is not None and all(e.is_set() for e in turns.over.values()):
            del self._turns[batch]

    async def pre_sample(self, cursor: Cursor, subject: Subject) -> str | None:
        """Answer a sample on a cursor with hooks (`tau._code_hooks`, read from its configuration
        branch): new input with a `code` call of them, and what that call answered with a reply
        of that text."""
        walk = cursor.walk()
        last = walk[-1]
        groups = groups_on(values_of(cursor, cursor.id))
        own = Author.Extension(self.name)
        if groups and new_messages(walk):
            source = hook_source(groups)
            call = Part.Call(f"{HOOK_CALL}{last.id}", "code", json.dumps({"source": source}))
            subject.draft = Draft(Body.Assistant([call], Stop.Tools), [], own)
        elif isinstance(last.body, Body.Results) and walk[-2].by == own:
            outcome = last.body.outcomes[0][1]
            if isinstance(outcome, Outcome.Ok) and outcome.value != NOTHING:
                subject.draft = Draft(Body.Assistant([Part.Text(outcome.value)], Stop.End), [], own)
        return None

    async def store(self, node: NodeHandle, text: Annotated[str, "the text to keep"]) -> str:
        """Keep text outside the conversation and get the id of the node that holds it. It is
        not shown to you again; read it back in `code` with `slots[id]`. `recall` does not
        search it."""
        return f"node {node.append(node.id, Body.Custom(SLOT, text))}"

    async def code(
        self,
        node: NodeHandle,
        call: ToolCaller,
        progress: Progress,
        source: Annotated[str, "the Python script to run"],
    ) -> str:
        """Run a Python script that calls your tools, and get back what it prints and the value of
        its last expression. Every other tool you have is a function of the same name that returns
        its text; give arguments by name: `out = read(path="x.txt")` (positional ones fill the
        required first). An error raises `ToolError`, as does an image when your model takes none.
        `store(text)` keeps text and returns its node id; `slots[id]` reads a node's text. With
        the `recall` tool, `recall(query)` returns node ids. `walk()` is the conversation so far:
        a list of dicts with id, kind ("user", ...), by and text.
        Only a background script (`background=True`) can call `Bot(...)`; it then stays, as a
        bot: `Bot(on_message=scan, every=send_update, rate=30)` collects, reports,
        `Bot(on_message=report)` answers messages, `Bot(every=check, rate=30)` watches.
        `on_message` and `every` are top-level defs: `def scan(m):` gets one message, `m["text"]`
        and `m["sender"]` (the job or agent that sent it; None from a person);
        `def send_update():` takes nothing and runs at most every `rate` seconds, on ticks from a
        timer job: cancel the bot, never its timer. State is top-level variables (`global n` in a
        def to set one). What the script starts after `Bot(...)` reports to the bot, before it to
        you: `Bot(on_message=report)`, then
        `agent(task=t, background=True)` per task `t`; each answer is one `report(m)`:
        `m["sender"]` is its job's label (`agent` returns a sentence starting with it),
        `m["text"]` is `agent finished:\\nagent:P:K answered:\\n` then the answer:
        `m["text"].split("answered:\\n", 1)[-1]`. An error in a def is sent to you; the third in a
        row ends the bot: do not catch it. A `while True: sleep` loop cannot hear messages.
        Without `Bot` a background script is over when it ends; its prints reach you then, `send`
        at once. `pre_sample(f)`, `unhook(f)` and `receive()` (it never waits) remain for anything
        else. `help(read)` or `help(Bot)` describes one; `dir()` lists names. `parent` is the cursor
        that started you, or None.
        Variables, functions and classes stay for your next script; code calls in one reply run
        in order, each starting with what those before it left.
        Only collections, functools, itertools, json, math, re and textwrap import; there is no
        `open`, `eval` or `exec`: files, processes and network are the tools'. `store`, `slots`,
        `walk`, `messages`, `Bot`, `pre_sample`, `receive`, `unhook`, `help`, `ToolError`,
        `parent` and `job_can_read` are helpers, not tools; `messages` is a list: the messages
        this reply answers (in a hook, the new ones).
        Every tool is also `tools.name` (`tools["name"]`); one named like a module, builtin or
        helper is only that: you are told which."""
        if _WITHIN.get():
            raise ToolError(
                "a script runs another script only in the background: code(source, background=True)"
            )
        return await self._script(node, call, progress, source)

    async def _script(
        self, node: NodeHandle, call: ToolCaller, progress: Progress, source: str
    ) -> str:
        script = _compiled(source)
        options = node.options()
        session = _Session(node, call, Run(options.seconds), progress)
        if _firing(node, self.name):
            return await _fire(session, node, options.state_bytes)
        session.groups.append(session.target)
        given = session.namespace()
        namespace = dict(given)
        session.enter(namespace, script, session.target)
        before = latest(node.tree, node.id)
        notes = [] if before is None else restore(before, namespace, session.defined)
        # As in `_fire`: the baseline is the restored namespace saved again, not the stored bytes.
        baseline, _ = save(namespace, given, session.defined, options.state_bytes)
        told = (node.cursor_id, tuple(session.shadowed))
        if session.shadowed and told not in self._told:  # once for a cursor, not on every call
            self._told.add(told)
            notes.append(notice(session.shadowed))
        notes.extend(misuses(source, session.shadowed))
        ran = await _ran(session, script, namespace)
        state, lost = save(namespace, given, session.defined, options.state_bytes)
        installs = bool(session.target.hooks) and ran.error is None
        kept: int | None = None
        if installs or state != baseline:  # an unchanged namespace is found where it was
            kept = node.append(node.id, state.body())
        groups = session.result(kept if installs else None, ran.error is not None)
        if groups != session.installed:
            extend(node, node.cursor_id, hooks_body(groups), value=True)
        if not groups and ran.error is None:
            notes.extend(_uninstalled(node, script, namespace))
        said, error = _said(script, ran, "".join(session.printed), _tools(given), node.tools())
        return _answer(said, [*notes, *lost], error)


def _uninstalled(node: NodeHandle, script: Script, namespace: dict[str, object]) -> list[str]:
    """For a job's script that ends with no hook: a note for each top-level `def` of it whose one
    parameter is `messages`, a hook it defined but did not install, so the job is over."""
    if not is_job(node.cursor(node.cursor_id).labels, node.reference_walk(node.cursor_id)):
        return []
    return [
        f"note: {name}(messages) is defined, not installed, so this job is over: a bot calls "
        f"pre_sample({name}) before its script ends"
        for name, _ in script.definitions
        if isinstance(made := namespace.get(name), types.FunctionType)
        and list(inspect.signature(made).parameters) == ["messages"]
    ]


def _firing(node: NodeHandle, extension: str) -> bool:
    """Whether the batch of `node` is a firing of a cursor's hooks: the `code` call that
    `CodeMode.pre_sample` drafted, not one a model made."""
    batch = node.node
    if batch.by != Author.Extension(extension) or not isinstance(batch.body, Body.Assistant):
        return False
    return any(isinstance(p, Part.Call) and p.id.startswith(HOOK_CALL) for p in batch.body.parts)


async def _ran(session: _Session, script: Script, namespace: dict[str, object]) -> Ran:
    """Run `script` in `namespace` on a worker thread, as `session`'s; what it bound is noted
    in `session.defined`, and `job_can_read` is written down and taken out of `namespace`."""
    node = session.node
    namespace[CAN_READ] = reads(values_of(node, node.cursor_id))
    _WITHIN.set(True)  # the thread, and each call it makes, start from this context
    try:
        ran = await asyncio.to_thread(session.run.execute, script, namespace)
    except asyncio.CancelledError:
        session.run.stop()
        raise
    await asyncio.to_thread(session.noted)
    namespace.pop(CAN_READ, None)
    _define(script, namespace, session.defined)
    return ran


def _state_at(node: NodeHandle, id: int) -> State:
    """The state node `id` holds. `ValueError` if it is not a `code_state` node."""
    state = State.of(node.tree.node(id).body)
    if state is None:
        raise ValueError(f"node {id}, a hook group's state, is not a code_state node")
    return state


async def _fire(session: _Session, node: NodeHandle, limit: int) -> str:
    """Run a cursor's hooks (D39 section 4): each group in a namespace of its own, restored from
    its state, then saved. A state that differs from the restored one saved again (not from the
    stored bytes, which another pickling may spell differently) is written under the cursor's
    reference, then a `code_hooks` node that names it, and the reference moves there; nothing is
    written on the line. The answer is what the hooks printed and what the last one returned."""
    notes: list[str] = []
    changed: list[tuple[_Held, State]] = []
    last: tuple[Script, Ran, Collection[str]] | None = None
    for held in list(session.groups):
        if not held.hooks:
            continue
        script = Script.of(calls_of(held.hooks))
        session.reaching(held)
        given = session.namespace()
        namespace = dict(given)
        session.enter(namespace, script, held)
        notes += restore(_state_at(node, held.state), namespace, session.defined)
        # The baseline is the restored namespace saved again, not the stored bytes: a value
        # that unpickles and pickles to other bytes (a set built with deletions, in another
        # process) would otherwise look changed by a hook that only read it.
        before, _ = save(namespace, given, session.defined, limit)
        last = (script, ran := await _ran(session, script, namespace), _tools(given))
        state, lost = save(namespace, given, session.defined, limit)
        notes += lost
        if state != before:
            changed.append((held, state))
        if ran.error is not None:
            break
    if last is None:
        return NOTHING
    _keep(session, node, changed, failed=last[1].error is not None)
    said, error = _said(last[0], last[1], "".join(session.printed), last[2], node.tools())
    return _answer(said, notes, error)


def _keep(
    session: _Session, node: NodeHandle, changed: list[tuple[_Held, State]], *, failed: bool
) -> None:
    """Write what a firing changed under the cursor's reference: each new state, as a value, then
    the `code_hooks` node naming them, and move the reference there. A firing that `failed`
    keeps its states and changes no hook. Nothing if nothing changed."""
    if not changed and session.result(None, failed) == session.installed:
        return
    under = definition_end(node, node.cursor_id)
    for held, state in changed:
        under = value_child(node, under, state.body())
        held.state = under
    hooks = value_child(node, under, hooks_body(session.result(None, failed)))
    node.set_reference(node.cursor_id, hooks)
