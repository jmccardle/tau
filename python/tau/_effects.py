"""The effects: what performing one job means, each ending in what to answer.

No effect touches the session except to read it. The driver answers.
"""

import asyncio
import json
import math
import sys
import traceback
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, replace
from typing import cast

from tau import trace
from tau._config import ConfigError, ModelConfig, Unconfigured, configured
from tau._config_layers import ModelCatalog
from tau._core import (
    Answer,
    Author,
    Draft,
    Image,
    Job,
    MissingImage,
    Outcome,
    Part,
    RunCall,
    SampleEnd,
    Session,
)
from tau._events import CallArgs, CallNamed, Delta, Retrying, TextDelta, ThinkingDelta, ToolProgress
from tau._handles import Cursor, NodeHandle, Subject
from tau._hook_order import HookOrder
from tau._hub import Hub
from tau._images import count, images_problem, outcome_images, refused, walk_problem
from tau._protocols import (
    CallDraft,
    Clock,
    CursorHook,
    Extension,
    Finish,
    Progress,
    Provider,
    SampleError,
    Tool,
    ToolHook,
)
from tau._reach import with_offered
from tau._tool_caller import ToolCaller
from tau._tools import FunctionTool, ToolError
from tau._values import Context


async def run_hooks(  # noqa: PLR0913, PLR0917 - a hook job and all it is run with
    job: Job.Hooks,
    subject: Subject,
    extensions: Sequence[Extension],
    cursor_for: Callable[[Extension], Cursor],
    failed: Callable[[str, str, str], None],
    tools: Collection[str] = (),
) -> Answer:
    """Every extension's hook for the point, in the order of `extensions` (the point's hook
    order, D28). The first string halts; an exception, or a hook that breaks its contract
    (returns what is not a `str` or `None`, leaves a `draft` that is not a `Draft`, sets
    `subject.tools` anywhere but `pre_sample` or to what is not names among `tools`), fails the
    step with `"Type: msg"` and its traceback on stderr; otherwise the subject's draft comes
    back. A failure is also reported as
    `failed(point, extension name, "Type: msg")`, once, before the answer."""
    name = job.point.name
    for ext in extensions:
        hook = cast("CursorHook | None", getattr(ext, name, None))
        if hook is None:
            continue
        cursor = cursor_for(ext)
        try:
            with trace.span("hook", f"{name} {ext.name}"):
                stop = await hook(cursor, subject)
            _check_cursor_hook(name, ext, stop, subject, tools)
        except (Exception, asyncio.CancelledError) as e:
            if not _hook_failed(e):
                raise
            error = describe_failure(e)
            failed(name, ext.name, error)
            return Answer.HookFailed(error)
        finally:
            cursor.retire()
        if stop is not None:
            return Answer.Hooks(stop, None, ext.name)
    return Answer.Hooks(None, subject.draft)


def _hook_failed(error: BaseException) -> bool:
    """Whether `error` out of a hook is the hook's failure. A `CancelledError` is one unless
    the driver is cancelling this task (`stop`, `abort`): a hook that cancels something and
    awaits it leaks one out, and the cursor must not be left busy with nothing recorded."""
    if not isinstance(error, asyncio.CancelledError):
        return True
    task = asyncio.current_task()
    return task is None or task.cancelling() == 0


def describe_failure(error: BaseException) -> str:
    """`"Type: msg"` for a failed hook, with its traceback on stderr (it has absolute paths, so
    never in the log)."""
    traceback.print_exception(error, file=sys.stderr)
    return f"{type(error).__name__}: {error}"


def _check_cursor_hook(
    point: str, ext: Extension, stop: object, subject: Subject, tools: Collection[str]
) -> None:
    _check_offer(point, ext, subject.tools, tools)
    if stop is not None and not isinstance(stop, str):
        raise TypeError(f"{point} of extension {ext.name!r} returned {stop!r}, not a str or None")
    if subject.draft is not None and not isinstance(subject.draft, Draft):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError(
            f"{point} of extension {ext.name!r} left {subject.draft!r} as the draft, not a Draft"
        )


def _check_offer(
    point: str, ext: Extension, offered: Sequence[str] | None, tools: Collection[str]
) -> None:
    """`subject.tools` is `None`, or at `pre_sample` a list of the names of `tools`."""
    if offered is None:
        return
    where = f"{point} of extension {ext.name!r}"
    if point != "pre_sample":
        raise ValueError(f"{where} set tools: only pre_sample says which tools a sample is offered")
    if isinstance(offered, str) or not all(isinstance(n, str) for n in offered):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError(f"{where} set tools to {offered!r}, not a sequence of tool names")
    unknown = sorted(set(offered) - set(tools))
    if unknown:
        raise ValueError(
            f"{where} set tools to unknown names {unknown}; the tools are {sorted(tools)}"
        )


def _check_tool_hook(point: str, ext: Extension, stop: object, draft: CallDraft) -> None:
    if stop is not None and not isinstance(stop, str):
        raise TypeError(f"{point} of extension {ext.name!r} returned {stop!r}, not a str or None")
    if draft.outcome is None and point == "pre_result":
        raise TypeError(f"{point} of extension {ext.name!r} cleared the outcome it was given")
    if draft.outcome is not None and not isinstance(draft.outcome, Outcome):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError(
            f"{point} of extension {ext.name!r} set the outcome to {draft.outcome!r}, "
            "not an Outcome"
        )
    if not isinstance(draft.args_raw, str):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError(
            f"{point} of extension {ext.name!r} set args_raw to {draft.args_raw!r}, not a str"
        )


NO_MODEL_HINT = "; /model sets one (`--model NAME` or the `default_model` setting starts with one)"
"""What follows the `Unconfigured` message in a failed sample: a TUI user types `/model`, and a
`tau -p` or `tau serve` user, who cannot, starts with a model."""


async def _finish[T](task: asyncio.Future[T]) -> None:
    """Wait for `task`, cancelling it first if we are cancelled."""
    try:
        await asyncio.wait([task])
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait([task])


class _Run:
    """The run of text, thinking, or call arguments whose deltas have arrived but whose part
    has not: its `kind` (`"text"`, `"thinking"`, `"call"`), the deltas' text, and for a call
    the id and tool `CallNamed` gave."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.chunks: list[str] = []
        self.call: CallNamed | None = None

    @property
    def text(self) -> str:
        return "".join(self.chunks)

    def part(self) -> Part | None:
        """The part this run's text would have been; a call that never finished is not one."""
        if not self.text:
            return None
        if self.kind == "thinking":
            return Part.Thinking(self.text)
        return Part.Text(self.text) if self.kind == "text" else None

    def check(self, part: Part) -> None:
        """Raise `SampleError` unless `part` is the part this run was streaming."""
        match part:
            case Part.Text(text=text):
                kind, said = "text", text
            case Part.Thinking(text=text):
                kind, said = "thinking", text
            case Part.Call(id=cid, tool=tool, args_raw=args):
                kind, said = "call", args
                if self.call is not None and (self.call.id, self.call.tool) != (cid, tool):
                    raise SampleError(
                        f"call part {cid!r} {tool!r} does not match the call streamed "
                        f"({self.call.id!r} {self.call.tool!r})"
                    )
            case _:
                raise SampleError(f"provider yielded a part this driver does not know: {part}")
        if kind != self.kind:
            raise SampleError(f"provider yielded a {kind} part while streaming {self.kind}")
        if said != self.text:
            raise SampleError(
                f"the {kind} part {said!r} is not the text streamed for it ({self.text!r})"
            )


def _failed(error: Exception, *, internal: bool = False) -> SampleEnd:
    """The end of a failed sample. The failure goes into `meta` under `error`: `message`, and
    `status` and `retry_after` when the error has them and they are finite (strict JSON has no
    infinity). An `internal` failure (the provider raised something other than `SampleError`)
    has the message `"<Type>: <msg>"` and `internal: true`. If the provider's own `meta` has an
    `error` key, it is kept as `error.provider` beside the driver's detail. With no parts
    nothing is saved and core writes a `sample_error`."""
    meta = getattr(error, "meta", None)
    said: dict[str, object] = {} if meta is None else json.loads(meta)
    message = f"{type(error).__name__}: {error}" if internal else str(error)
    detail: dict[str, object] = {"message": message}
    for key in ("status", "retry_after"):
        value = getattr(error, key, None)
        if value is not None and not (isinstance(value, float) and not math.isfinite(value)):
            detail[key] = value
    if internal:
        detail["internal"] = True
    if "error" in said:
        detail["provider"] = said["error"]
    return SampleEnd.Failed(message, json.dumps({**said, "error": detail}, allow_nan=False))


class SampleRun:
    """One sample: streams the provider into parts and forwards its deltas to `on_delta`;
    `cancel` stops it."""

    def __init__(  # noqa: PLR0913, PLR0917 - what one sample is given
        self,
        providers: Mapping[str, Provider],
        catalog: ModelCatalog,
        session: Session,
        cursor: int,
        tools: Sequence[Tool],
        chosen: bool,
        on_delta: Callable[[Delta], None],
        model_at: Callable[[int], str],
    ) -> None:
        # Read at dispatch: I1, the request is `walk(at)` as `at` stands (the config is in it).
        with trace.span("driver", "request"):
            self._at = session.cursor(cursor).at
            # The images go with the walk, read from the session where a node has none (D30).
            self._missing: str | None = None
            try:
                self._walk = session.tree.walk(self._at, images=True)
            except MissingImage as e:
                self._walk = session.tree.walk(self._at)
                self._missing = str(e)
        self._model_at = model_at
        self._providers = providers
        self._catalog = catalog
        self._tools = tools
        self._chosen = chosen  # a hook chose the offer: the reply records it (`tau._reach`)
        self._on_delta = on_delta
        self._open: _Run | None = None
        self._indices: dict[str, int] = {}  # the provider's own index of each call it named
        self._parts: list[Part] = []
        self._waiting: tuple[Retrying, float] | None = None  # the retry wait, and when it ends
        self._task: asyncio.Future[Finish] | None = None
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        if self._task is not None:
            self._task.cancel()

    def _ready(self) -> tuple[ModelConfig, Provider]:
        """The model and provider of this sample, checked: the model resolves, its provider is
        here and finds no problem with it, and the walk's images can go to it (D30 section 6:
        failing early, before any request). `SampleError` otherwise, and where no model is
        configured (`Unconfigured`, D39) one that says what sets one (`NO_MODEL_HINT`)."""
        try:
            name = self._model_at(self._at)
        except Unconfigured as e:
            raise SampleError(f"{e}{NO_MODEL_HINT}") from e
        try:
            model = self._catalog.resolve(name)
        except ConfigError as e:
            raise SampleError(str(e)) from e
        provider = self._providers.get(model.provider)
        if provider is None:
            raise SampleError(
                f"model {model.model!r} names provider {model.provider!r}, which is not one of "
                f"{sorted(self._providers)}; `tau config check` reports this"
            )
        if problems := provider.check(model):  # any Exception: an internal failure
            raise SampleError(f"model {model.model!r} ({provider.name}): " + "; ".join(problems))
        if self._missing is not None:
            raise SampleError(f"the walk names an image the session does not have: {self._missing}")
        if (problem := walk_problem(self._walk, name, model, provider)) is not None:
            raise SampleError(problem)
        return model, provider

    async def _stream(self) -> Finish:
        finish: Finish | None = None
        model, provider = self._ready()
        async with aclosing(provider.sample(self._walk, model, self._tools)) as stream:
            async for item in stream:
                if finish is not None:
                    raise SampleError("provider yielded after its finish")
                if isinstance(item, Finish):
                    if self._open is not None:
                        raise SampleError(f"provider finished with a {self._open.kind} unfinished")
                    finish = item
                elif isinstance(item, Delta):
                    self._delta(item)
                elif not isinstance(item, Part):  # pyright: ignore[reportUnnecessaryIsInstance]
                    raise SampleError(f"provider yielded {item!r}: not a part, delta or finish")
                else:
                    if self._open is not None:
                        self._open.check(item)
                    self._parts.append(item)
                    self._open = None
        if finish is None:
            raise SampleError("provider ended without a finish")
        return finish

    def _delta(self, delta: Delta) -> None:
        if isinstance(delta, Retrying):  # no part is forming: nothing was yielded before a retry
            self._waiting = (delta, asyncio.get_running_loop().time() + delta.seconds)
            self._on_delta(delta)
            return
        self._waiting = None
        kind = (
            "text"
            if isinstance(delta, TextDelta)
            else "thinking"
            if isinstance(delta, ThinkingDelta)
            else "call"
        )
        if isinstance(delta, CallArgs) and (
            self._open is None or self._open.call is None or self._open.call.index != delta.index
        ):
            raise SampleError(
                f"provider streamed arguments of call {delta.index} with no such call named"
            )
        if self._open is not None and self._open.kind != kind:
            raise SampleError(f"provider streamed {kind} before finishing a {self._open.kind} part")
        if isinstance(delta, CallNamed):
            if self._open is not None:
                raise SampleError("provider named a call before finishing the one streaming")
            self._indices[delta.id] = delta.index
            self._open = _Run(kind)
            self._open.call = delta
        else:
            self._open = self._open or _Run(kind)
            self._open.chunks.append(delta.text)
        self._on_delta(delta)

    def _unfinished(self) -> list[Part]:
        """The parts so far, and the text or thinking whose deltas arrived without a part."""
        open_ = self._open.part() if self._open is not None else None
        return self._parts if open_ is None else [*self._parts, open_]

    def catch_up(self) -> list[Delta]:
        """The deltas that draw what has streamed so far, for a client that starts watching
        mid-sample: each part not in the tree yet (the reply is saved when the sample ends),
        its calls under the index the provider gave them (a call that was never named in the
        stream was never drawn, so it is not replayed), then the text of the part still open.
        During a retry wait (nothing has streamed) it is that `Retrying`, with the seconds left."""
        if self._waiting is not None:
            said, ends = self._waiting
            left = round(ends - asyncio.get_running_loop().time(), 1)
            return [replace(said, seconds=left)] if left > 0 else []
        deltas: list[Delta] = []
        for part in self._parts:
            match part:
                case Part.Text(text=text) if text:
                    deltas.append(TextDelta(text))
                case Part.Thinking(text=text) if text:
                    deltas.append(ThinkingDelta(text))
                case Part.Call(id=cid, tool=tool, args_raw=args) if cid in self._indices:
                    index = self._indices[cid]
                    deltas += [
                        CallNamed(index, cid, tool),
                        *([CallArgs(index, args)] if args else []),
                    ]
                case _:
                    pass  # an empty text or thinking, or a call never streamed: nothing was drawn
        run = self._open
        if run is not None and run.text:
            if run.call is not None:
                deltas += [run.call, CallArgs(run.call.index, run.text)]
            else:
                deltas.append(
                    TextDelta(run.text) if run.kind == "text" else ThinkingDelta(run.text)
                )
        elif run is not None and run.call is not None:
            deltas.append(run.call)
        return deltas

    async def run(self) -> Answer:
        """What happened, for core to record: the parts so far and how the sample ended."""
        self._task = asyncio.ensure_future(self._stream())
        if self._cancelled:
            self._task.cancel()
        with trace.span("sample", "provider"):
            await _finish(self._task)
        if self._task.cancelled():
            return Answer.Sampled(self._unfinished(), SampleEnd.Cancelled())
        error = self._task.exception()
        if error is None:  # a sample that finished before the abort reached it stays whole
            finish = self._task.result()
            meta = finish.meta
            if self._chosen:
                meta = with_offered(meta, [t.name for t in self._tools])
            return Answer.Sampled(self._parts, SampleEnd.Finished(finish.stop, finish.reason, meta))
        if self._cancelled:  # a sample that failed after the abort is an abort
            return Answer.Sampled(self._unfinished(), SampleEnd.Cancelled())
        if isinstance(error, SampleError):
            return Answer.Sampled(self._unfinished(), _failed(error))
        if not isinstance(error, Exception):
            raise error
        # Anything else the provider raised fails this sample only; the traceback has absolute
        # paths, so it goes to stderr, never the log.
        traceback.print_exception(error, file=sys.stderr)
        return Answer.Sampled(self._unfinished(), _failed(error, internal=True))


class _HookError(Exception):
    """A tool hook failed: the call is `Err(message)`, blamed on `author`."""

    def __init__(self, author: Author, message: str) -> None:
        super().__init__(message)
        self.author = author


@dataclass(frozen=True)
class _CallWithin:
    """A call a running tool makes through its `ToolCaller`: what a `RunCall` says of a call
    the model made."""

    id: str
    tool: str
    args_raw: str


class CallRun:
    """One call of a batch: `pre_tool` hooks, the tool, `pre_result` hooks.

    `offered` is the call's reach: the names of the tools the sample that made the call was
    offered (as its reply records them, `tau._reach`), or `None` when that is not known (all): a
    registered tool outside it is not run (`tool not offered: X`), and hooks see it as
    `CallDraft.reach`.
    `abort` cancels the tool; a hook that is running finishes (Q34). A tool that opted in
    (`tool_keywords` names it) is given a `Progress` that turns each call into
    `on_progress(ToolProgress(node, call id, text))` on the loop while the tool runs, and does
    nothing before or after. A function tool that takes a `ToolCaller` is given one: each call
    it makes is a `CallRun` of its own, offered what that `ToolCaller` reaches (this call's
    offer, or less: `ToolCaller.within`), aborted with this call, showing its progress as this
    call's.
    """

    def __init__(  # noqa: PLR0913 - what one call needs to run
        self,
        call: RunCall | _CallWithin,
        node: Callable[[str], NodeHandle],
        tools: Mapping[str, Tool],
        order: HookOrder,
        *,
        context: Context,
        owners: Mapping[str, str],
        batch: int,
        tool_keywords: Mapping[str, frozenset[str]],
        on_progress: Callable[[ToolProgress], None],
        offered: Collection[str] | None = None,
        image_problem: Callable[[Sequence[Image]], str | None] = lambda _: None,
    ) -> None:
        self.id = call.id
        self._image_problem = image_problem
        self._offered = offered
        self._tool = call.tool
        self._args_raw = call.args_raw
        self._node = node
        self._tools = tools
        self._order = order
        self._context = context
        self._owners = owners
        self._batch = batch
        self._tool_keywords = tool_keywords
        self._on_progress = on_progress
        self._task: asyncio.Future[Outcome] | None = None
        self._aborted = False
        self._showing = False
        self._within: set[CallRun] = set()
        self._made = 0

    def abort(self) -> None:
        self._aborted = True
        self._showing = False
        for run in tuple(self._within):
            run.abort()
        if self._task is not None:
            self._task.cancel()

    async def run(self) -> Answer:
        outcome, by = await self._outcome()
        return Answer.CallDone(self.id, outcome, by)

    async def _outcome(self) -> tuple[Outcome, Author]:
        # Outcomes the driver writes itself skip `pre_result`.
        if self._aborted:
            return Outcome.Interrupted(), Author.Tools()
        if (
            self._offered is not None
            and self._tool in self._tools
            and self._tool not in self._offered
        ):
            return Outcome.Err(f"tool not offered: {self._tool}"), Author.Tools()
        reach = None if self._offered is None else tuple(self._offered)
        draft = CallDraft(self.id, self._tool, self._args_raw, reach=reach)
        by: Author = Author.Tools()
        try:
            answered = await self._hooks("pre_tool", draft)
            if answered is not None:
                by = answered
            if draft.outcome is None:
                if self._aborted:
                    return Outcome.Interrupted(), Author.Tools()
                draft.outcome = await self._run(draft.args_raw)
                if isinstance(draft.outcome, Outcome.Interrupted):
                    return draft.outcome, Author.Tools()
            edited = await self._hooks("pre_result", draft)
            if edited is not None:
                by = edited
        except _HookError as e:
            return Outcome.Err(str(e)), e.author
        assert draft.outcome is not None
        return self._checked(draft.outcome), by

    def _checked(self, outcome: Outcome) -> Outcome:
        """`outcome`, or the `Err` it becomes when it holds images the batch's model cannot take
        (D30 section 6): nothing is dropped without the model being told."""
        problem = self._image_problem(outcome_images(outcome))
        if problem is None or not isinstance(outcome, Outcome.Ok):
            return outcome
        return refused(outcome, self._tool, problem)

    async def _hooks(self, name: str, draft: CallDraft) -> Author | None:
        """Run each extension's tool hook in the point's hook order (D28), every one even after
        the outcome is set (a later hook sees it and may change it). Returns the last extension
        that changed the outcome. A string makes the outcome `Err(string)` and ends the hooks. A
        hook that raises or breaks its contract raises `_HookError`: `"Type: msg"`, its
        traceback on stderr."""
        changed: Author | None = None
        for ext in self._order.at(name):
            hook = cast("ToolHook | None", getattr(ext, name, None))
            if hook is None:
                continue
            author = Author.Extension(ext.name)
            before = draft.outcome
            handle = self._node(ext.name)
            try:
                with trace.span("hook", f"{name} {ext.name}"):
                    stop = await hook(handle, draft)
                _check_tool_hook(name, ext, stop, draft)
            except (Exception, asyncio.CancelledError) as e:
                if not _hook_failed(e):
                    raise
                raise _HookError(author, describe_failure(e)) from e
            finally:
                handle.retire()
            if stop is not None:
                draft.outcome = Outcome.Err(stop)
                return author
            if draft.outcome is None:  # cleared: the tool will produce it, so no one answered
                changed = None
            elif draft.outcome != before:
                changed = author
        return changed

    def _progress(self) -> Progress:
        """The tool's `Progress`: callable from any thread; the event is made on the loop,
        and only if the call is still running there."""
        loop = asyncio.get_running_loop()

        def show(text: str) -> None:
            if self._showing:
                self._on_progress(ToolProgress(self._batch, self.id, text))

        def progress(text: str) -> None:
            if not isinstance(text, str):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise TypeError(f"progress takes str, not {type(text).__name__}")
            if not self._showing or not text:
                return
            try:
                loop.call_soon_threadsafe(show, text)
            except RuntimeError:  # the loop is closed: the call is over
                return

        return progress

    def _start(self, tool: Tool, args_raw: str) -> asyncio.Future[Outcome]:
        """Call the tool; raises if the call is not an awaitable (or raises itself)."""
        if isinstance(tool, FunctionTool):
            self._showing = True
            call = self._function_call(tool, args_raw)
        else:
            taken = self._tool_keywords.get(self._tool, frozenset())
            self._showing = "progress" in taken
            keywords: dict[str, object] = {}
            if "progress" in taken:
                keywords["progress"] = self._progress()
            if "call_id" in taken:
                keywords["call_id"] = self.id
            call = cast("Callable[..., Awaitable[Outcome]]", tool.call)(args_raw, **keywords)
        return asyncio.ensure_future(call)

    async def _function_call(self, tool: FunctionTool, args_raw: str) -> Outcome:
        """Call a tool made from a function: it is given the progress, the session `Context`,
        and (if it takes one) a handle bound to the extension that lists it, retired when the
        call is over."""
        handle = self._node(self._owners[tool.name]) if tool.takes_handle else None
        caller = self._caller() if tool.takes_caller else None
        try:
            return await tool.call(
                args_raw,
                progress=self._progress(),
                context=self._context,
                handle=handle,
                caller=caller,
            )
        finally:
            if handle is not None:
                handle.retire()
            if caller is not None:
                caller.retire()

    def _caller(self) -> ToolCaller:
        """The running tool's `ToolCaller` (D35 section 1)."""
        names = tuple(n for n in self._tools if self._offered is None or n in self._offered)

        def shown(progress: ToolProgress) -> None:
            self._on_progress(ToolProgress(progress.node, self.id, progress.text))

        async def call(tool: str, args_raw: str, reach: tuple[str, ...] | None) -> Outcome:
            if self._aborted:
                return Outcome.Interrupted()
            self._made += 1
            run = CallRun(
                _CallWithin(f"{self.id}/{self._made}", tool, args_raw),
                self._node,
                self._tools,
                self._order,
                context=self._context,
                owners=self._owners,
                batch=self._batch,
                tool_keywords=self._tool_keywords,
                on_progress=shown,
                offered=reach,
                image_problem=self._image_problem,
            )
            self._within.add(run)
            try:
                return (await run._outcome())[0]
            finally:
                self._within.discard(run)

        return ToolCaller(tuple(self._tools[n] for n in names), call, self._offered)

    async def _run(self, args_raw: str) -> Outcome:
        tool = self._tools.get(self._tool)
        if tool is None:
            return Outcome.Err(f"unknown tool: {self._tool}")
        try:
            self._task = self._start(tool, args_raw)
        except Exception as e:  # a `call` that is not async, or raises before it returns
            self._showing = False
            return Outcome.Err(describe_failure(e))
        if self._aborted:
            self._task.cancel()
        try:
            with trace.span("tool", self._tool):
                await _finish(self._task)
        finally:
            self._showing = False
        if self._task.cancelled():
            return Outcome.Interrupted()
        error = self._task.exception()
        if error is not None:
            # A ToolError is a message meant for the model; anything else is a bug in the tool.
            return Outcome.Err(
                str(error) if isinstance(error, ToolError) else describe_failure(error)
            )
        outcome = self._task.result()
        if not isinstance(outcome, Outcome.Ok | Outcome.Err):
            message = f"TypeError: tool {self._tool!r} answered {outcome!r}, not an Ok or Err"
            print(message, file=sys.stderr)
            return Outcome.Err(message)
        return outcome


def image_gate(
    providers: Mapping[str, Provider],
    catalog: Callable[[], ModelCatalog],
    session: Session | None,
    model_at: Callable[[int], str],
) -> Callable[[int, Sequence[Image]], str | None]:
    """The image rule at a node (D30 section 6): the problem with sending `images` to the model
    in force there, from `catalog`'s models, or `None`. A call's images (`call_gate`) and a
    user's (D31, at `input`/`send` and after the `pre_input` hooks) are held to it. Nothing is
    resolved for no images. An image without its bytes (taken from a node loaded from disk) is
    checked with the bytes the session keeps for it. Where no model is configured (D39) there is
    no rule yet: the sample is held to it once one is."""

    def problem(node: int, images: Sequence[Image]) -> str | None:
        if not images:
            return None
        name = configured(lambda: model_at(node))
        if name is None:
            return None
        try:
            model = catalog().resolve(name)
        except ConfigError as e:
            return f"the model at node {node} cannot be read: {e}"
        try:
            whole = [_with_bytes(session, i) for i in images]
        except MissingImage as e:
            return f"an image is not one this session holds: {e}"
        return images_problem(whole, name, model, providers.get(model.provider))

    return problem


def call_gate(
    providers: Mapping[str, Provider],
    context: Context,
    model_at: Callable[[int], str],
    node: int,
) -> Callable[[Sequence[Image]], str | None]:
    """The image rule for the calls of the batch at `node`: `image_gate` there, with `context`'s
    catalog. Resolved when a call first answers with images, so a batch without any reads no
    config."""
    gate = image_gate(providers, lambda: context.catalog, context.session, model_at)
    return lambda images: gate(node, images)


def input_checked(
    hooks: Callable[[], Awaitable[Answer]],
    gate: Callable[[Sequence[Image]], str | None],
) -> Callable[[], Awaitable[Answer]]:
    """The effect of a `pre_input` job: `hooks`, then the image rule over the draft they leave
    (D31: a hook may add images, as `@path` does). A draft whose images cannot go halts the step
    with why, as a hook's halt does: the input is removed and its client told."""

    async def effect() -> Answer:
        answer = await hooks()
        if isinstance(answer, Answer.Hooks) and answer.stop is None and answer.draft is not None:
            images = answer.draft.body.images
            if (problem := gate(images)) is not None:
                return Answer.Hooks(f"{count(len(images))} not sent: {problem}", None)
        return answer

    return effect


def open_for_tool(
    session: Session, clock: Clock, hub: Hub, poke: Callable[[], None], node: int
) -> int:
    """Open a cursor at `node` for a tool argument of `"new"`."""
    cursor = session.open(node, Author.Tools(), clock.now())
    hub.sync()
    poke()
    return cursor


def _with_bytes(session: Session | None, image: Image) -> Image:
    if image.data is not None or session is None:
        return image
    return session.tree.image(image)

