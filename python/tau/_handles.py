"""What a hook is handed: a cursor or node handle, and the thing it works on; and the tree
handle an extension's `start` is handed, which lives until its `stop` (D32 section 4)."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, Protocol

from tau._config import ModelConfig, model_config
from tau._core import (
    Author,
    Body,
    Config,
    CursorState,
    Draft,
    Ending,
    HandleWrites,
    Image,
    ItemData,
    Node,
    NoSuchCursor,
    NotInHook,
    Session,
    Tree,
)
from tau._counts import Counting, RequestCount, Span
from tau._events import Notice, NoticeLevel, notice_level
from tau._markers import UndoMarker
from tau._values import DefinitionError, Kind, Model, kind_of

Poke = Callable[[], None]
"""Tells the driver's pump a handle call may have woken a cursor."""

Changed = Callable[[], None]
"""Tells the driver a handle call changed the session: it publishes the difference."""

Now = Callable[[], int]
"""The driver's clock, in milliseconds."""

Notify = Callable[[str | None, Notice], None]
"""Sends a `Notice` to a client, or to every client for `None`; dropped if it is not connected."""

Spawn = Callable[[str, Coroutine[Any, Any, object]], "asyncio.Task[None]"]
"""The driver's `spawn` for an extension: a task it watches and cancels at the extension's stop."""

Images = Callable[[int, Sequence[Image]], list[Image]]
"""The image rule for an input to a cursor: the images with their bytes, or `ValueError` saying
why they cannot go (`MissingImage` for one the session does not keep)."""

Rest = Callable[[int, int | None], Awaitable[Ending | None]]
"""The driver's wait for a cursor to come to rest, for the cursor (or `None`) that waits:
returns how its last step ended, or `None` if that is not known, or `Ending.Aborted()` if the
waiting cursor was aborted meanwhile."""

Abort = Callable[[int], None]
"""The driver's abort of a cursor's step. Safe to call from any thread: it returns once the
loop has done it."""

Reverser = Callable[[str], Callable[..., Awaitable[object]] | None]
"""The `reverse` of the loaded extension of this name (D33), or `None` (not loaded, or none)."""

CursorWait = Callable[[int], Awaitable[None]]
"""A driver call on a cursor that returns once it is done: its close (abort, wait for rest,
close), or the wait until it is aborted or sent elsewhere (a handle's `aborted`)."""

Show = Callable[[int, str, str | None], None]
"""The driver's show of text on a cursor: `(cursor, extension, text or None)`."""
Tools = Callable[[], tuple[str, ...]]

Asker = Callable[[str, str, Kind, str | None, Callable[[], int]], Awaitable[object]]
"""The driver's question call for one cursor: `(text, expect, to, new_cursor) -> the checked and
converted answer, or None`. `new_cursor` opens the cursor a `CursorId` answer of `"new"` means."""


class OptionsReader(Protocol):
    """What a handle reads and checks options by: the driver's `ExtensionOptions`."""

    def at(self, extension: str, node: int) -> Any:
        """The extension's options instance at `node`."""
        ...

    def check_config(
        self, at: int, model: str | None, extensions: Mapping[str, Mapping[str, object]]
    ) -> None:
        """Raise `ConfigError` unless a `Config` node under `at` setting `model` and `extensions`
        is valid: a model in the catalog, options that fit their extension's type once folded."""
        ...

    def model(self, node: int) -> str:
        """The qualified name of the model the branch at `node` is on; `ConfigError` if none."""
        ...

    def models(self) -> tuple[str, ...]:
        """The qualified names of the models the catalog defines."""
        ...

    def resolved(self, name: str) -> ModelConfig:
        """The model named exactly `name` (qualified), as the next sample resolves it;
        `ConfigError` if the catalog has none."""
        ...

    def model_options(self, extension: str, model: str) -> Any:
        """The extension's section of the model `model`, as its `model_options` type;
        `ConfigError` if it declares none or the section does not fit."""
        ...

    def save(self, extension: str, changes: Mapping[str, object]) -> None:
        """Set the extension's options in the user's config file; `ConfigError` if they do not
        fit, or there is no file to write."""
        ...

    def saved(self, extension: str) -> Mapping[str, object]:
        """The options the user's config file itself sets for the extension, as JSON values;
        `ConfigError` if there is no file to read."""
        ...


def reopened(
    session: Session,
    cursor: int,
    open: Callable[[int], int],
    set_label: Callable[[str, int], None],
    set_reference: Callable[[int, int | None], None],
) -> int:
    """`reopen`, for whoever opens and labels as themselves: open a cursor at the closed
    `cursor`'s last node, move each of its labels onto it, and give it the closed cursor's
    reference (D39). `ValueError` if `cursor` is open, `NoSuchCursor` if it was never opened."""
    closed = dict(session.closed())
    if cursor in session.cursors():
        raise ValueError(f"cursor {cursor} is open")
    if cursor not in closed:
        raise NoSuchCursor(f"no cursor {cursor}")
    new = open(closed[cursor])
    for label, on in session.labels():
        if on == cursor:
            set_label(label, new)
    reference = session.reference(cursor)
    if reference is not None:
        set_reference(new, reference)
    return new


async def _ask(  # noqa: PLR0913, PLR0917 - a question's whole description
    asker: Asker,
    extension: str,
    text: str,
    expect: object,
    to: str | None,
    new_cursor: Callable[[], int],
) -> Any:
    """What `ask` does on either handle: read `expect` as a hint of the type language
    (`DefinitionError` if it is not one) and wait for the answer."""
    kind = kind_of(expect)
    if kind is None:
        raise DefinitionError(f"cannot ask for {expect!r}: not a type the driver can check")
    return await asker(extension, text, kind, to, new_cursor)


@dataclass
class Subject:
    """The mutable thing a cursor hook works on, by hook point.

    `draft` for `pre_input`, `pre_sample`, `pre_reply` (a hook may replace it;
    from `pre_sample` it is a reply that answers the sample). `node` for
    `post_reply` and `post_result`. `ending` for `post_step`. `pre_step` has
    none.

    `tools` is for `pre_sample` alone: the names of the tools this one sample is offered, or
    `None` (the start) for all of them. What the hooks leave in it is the offer; the next sample
    starts at `None` again. A name that is not one of the driver's tools, or any `tools` set at
    another point, fails the step as a hook that breaks its contract does.
    """

    draft: Draft | None = None
    node: Node | None = None
    ending: Ending | None = None
    tools: Sequence[str] | None = None


class TreeHandle:
    """What both handles share: reads of the whole session, and the writes that
    belong to no cursor, bound to an extension (which fills in `by`).

    A handle has no client: work on a cursor does not depend on who is watching it.

    Every call goes into Rust at once. Nothing here moves a cursor.
    """

    def __init__(
        self, wiring: "Handles", extension: str, own: int | None = None, *, gone: str | None = None
    ) -> None:
        self._wiring = wiring
        self._session = wiring.session
        self._read = wiring.options
        self._counts = wiring.counts
        # The node `model` and `resolved_model` mean by default: a cursor's, a batch's.
        self._here: Callable[[], int | None] = lambda: None
        self._now = wiring.now
        self._poke = wiring.poke
        self._changed = wiring.changed
        self._rest = wiring.rest
        self._abort = wiring.abort
        self._aborted = wiring.aborted
        self._close = wiring.close
        self._notify = wiring.notify
        self._own = own  # the cursor this handle works for, if it has one
        # A tree handle's writes sync at once. Only `Cursor` rebinds them to a hook: nothing
        # public takes a hook id, and `HandleWrites` is in the private `_core`.
        self._writes = HandleWrites(wiring.session, None)
        self._live = True
        self._gone = gone or f"the hook of extension {extension!r} has returned"
        self.extension = extension

    @property
    def by(self) -> Author:
        """The `Author` this handle's writes carry: `Author.Extension` with the extension's name."""
        return Author.Extension(self.extension)

    def retire(self) -> None:
        """Called by the driver when the hook coroutine returns, or for the handle an extension's
        `start` was given, when its `stop` has returned: the handle is dead. Its reads still work;
        everything else raises `NotInHook`."""
        self._live = False

    def _check(self) -> None:
        if not self._live:
            raise NotInHook(self._gone)

    # Reads

    @property
    def tree(self) -> Tree:
        """The session's nodes."""
        return self._session.tree

    def cursor(self, cursor: int) -> CursorState:
        """`cursor` as it stands now: `at`, `auto`, `items`, `labels`, `moves`, ..."""
        return self._session.cursor(cursor)

    def cursors(self) -> list[int]:
        """The ids of every open cursor."""
        return self._session.cursors()

    def closed(self) -> list[tuple[int, int]]:
        """Each closed cursor and its last node, in id order."""
        return self._session.closed()

    def label(self, label: str) -> int:
        """The cursor `label` is on (a closed cursor too); raises `NoSuchLabel`."""
        return self._session.label(label)

    def model(self, at: int | None = None) -> str:
        """The qualified name of the model the branch at node `at` is on: the last one a `Config`
        on the walk to `at` names, which a sample from there uses. `at` defaults to the cursor's
        node (a `Cursor`) or the batch's (a `NodeHandle`); a tree handle must give it
        (`ValueError`). `ConfigError` if no `Config` names a model, or one on the walk is
        malformed. A reply's own node is where the model it was sampled with is read."""
        node = self._here() if at is None else at
        if node is None:
            raise ValueError("model: this handle is on no node; say which with at=")
        return self._read.model(node)

    def resolved_model(self, name: str | None = None) -> ModelConfig:
        """The `ModelConfig` of the model `name` (a qualified name) in the catalog as it is now,
        the one a sample resolves, with its `context_window` and `sections`. `name` defaults to
        `model()`, so a tree handle must give it (`ValueError`). `ConfigError` if the catalog has
        no such model."""
        if name is None:
            name = self.model()
        return self._read.resolved(name)

    def model_options(self, name: str | None = None) -> Any:
        """This extension's section of the model `name`'s config (`models.X.<extension>`, D28
        section 7), built as the extension's `model_options` type; a model with no such section
        gives the type built with no arguments. `name` defaults to `model()`, so a tree handle
        must give it (`ValueError`). `ConfigError` if the extension declares no
        `model_options`, the catalog has no such model, or the section does not fit."""
        if name is None:
            name = self.model()
        return self._read.model_options(self.extension, name)

    @property
    def counter(self) -> str | None:
        """The key of the extension that offers the counter (D26), or `None`: then `count` is
        the meter's alone."""
        return self._counts.counter

    async def count(self, at: int | None = None) -> RequestCount:
        """What the walk to node `at` will cost as a request: a `RequestCount`, its `total` and a
        count for each node. Every count is a report, or a ceiling (the node's bytes) for what no
        report covers, unless the `counter` extension counts it better. `at` defaults to the
        cursor's node (a `Cursor`) or the batch's (a `NodeHandle`); a tree handle must give it
        (`ValueError`). `DefinitionError` if the counter counts what a report covers."""
        node = self._here() if at is None else at
        if node is None:
            raise ValueError("count: this handle is on no node; say which with at=")
        return await self._counts.count(node)

    async def count_call(self, at: int | None = None) -> int | None:
        """The server's own count of the request the walk to node `at` makes, with every tool
        offered (D26 section 8): the model's provider asks its count endpoint (llama.cpp's
        `/apply-template` and `/tokenize`), and the counter is shown the answer, which it may
        give as the `rendered` total of the next `count` of the same walk. `None` when the
        provider has no count endpoint for the model (a hosted API, or a request with an
        image). `at` defaults as `count`'s does. `SampleError` if the server fails the call."""
        node = self._here() if at is None else at
        if node is None:
            raise ValueError("count_call: this handle is on no node; say which with at=")
        return await self._counts.count_call(node)

    def spans(self, at: int | None = None) -> list[Span]:
        """The proved spans of the walk to node `at`, oldest first (D26 section 3): each is the
        nodes between two consecutive requests whose cost the two bills prove, with how. A span
        nothing proves is not listed, and neither is one a copy inherits (its count is in
        `count`). `at` defaults as `count`'s does."""
        node = self._here() if at is None else at
        if node is None:
            raise ValueError("spans: this handle is on no node; say which with at=")
        return self._counts.spans(node)

    # Writes

    def append(
        self,
        parent: int,
        body: Body,
        *,
        copied_from: int | None = None,
        derived_from: int | None = None,
    ) -> int:
        """Append a node under `parent` without moving any cursor. Returns its id.
        `copied_from` names the node this one repeats verbatim, `derived_from` the node whose
        walk its content was computed from (`NoSuchNode` if either is not a node)."""
        self._check()
        node = self._writes.append(
            parent, body, self.by, self._now(), copied_from=copied_from, derived_from=derived_from
        )
        self._changed()
        return node

    def append_root(self, config: Config) -> int:
        """Append a root (a detached tree) holding `config`, without moving any
        cursor. Returns its id."""
        self._check()
        node = self._writes.append_root(config, self.by, self._now())
        self._changed()
        return node

    def open(self, at: int) -> int:
        """Open a cursor at `at`; it wakes. Returns its id."""
        self._check()
        cursor = self._writes.open(at, self.by, self._now())
        self._changed()
        self._poke()
        return cursor

    def add_item(self, to: int, data: str) -> int:
        """Add this extension's item to a cursor's scratchpad; the cursor wakes."""
        self._check()
        item = self._writes.add_item(to, ItemData.Extension(self.extension, data))
        self._changed()
        self._poke()
        return item

    def remove_item(self, id: int) -> None:
        """Remove any item; raises `NoSuchItem`. Wakes nothing."""
        self._check()
        self._writes.remove_item(id)
        self._changed()

    def send(self, to: int, text: str, images: Sequence[Image] = ()) -> int:
        """Send `text` to cursor `to` as a `User` message authored by this extension, with
        `images` after it (D31), and turn its auto-step on: `to` takes the text at its next step
        (through its `pre_input` hooks) and answers. Needs no client. Returns the item. At most
        `MAX_INPUT_IMAGES` images, each an `Image` with its bytes or one the session keeps (only
        its `sha256` is read then). They are held to the model of `to`'s branch by the image rule
        a client's `send` meets: `ValueError` saying why they cannot go, `MissingImage` for one
        the session does not keep, and nothing is sent then. The rule runs again after
        `pre_input`; an input that fails there halts its step with why, which `rest` returns as
        `Ending.Halted`."""
        self._check()
        found = self._wiring.images(to, images) if images else []
        item = self._session.send(to, self.by, text, found)
        self._changed()
        self._poke()
        return item

    def tell(
        self,
        text: str,
        *,
        to: str | None = None,
        cursor: int | None = None,
        level: NoticeLevel = "info",
    ) -> None:
        """Send `text` as a `Notice` from this extension to client `to`, or to every connected
        client by default, about `cursor` at `level` (`"info"`, `"warning"` or `"error"`, D32
        section 2). `cursor` defaults to this handle's own: a `Cursor`'s, the batch's cursor of a
        `NodeHandle`, none (the session) for a tree handle. Dropped if `to` is not connected: a
        notice is for someone who is there. One to every client told by the extension's `start`
        (which runs before any client connects) **stands**: each client that connects later gets
        it after its snapshot, until the extension is stopped. `NoSuchCursor` if `cursor` is not
        open, `ValueError` for another level."""
        about = self._own if cursor is None else cursor
        if about is not None and about not in self._session.cursors():
            raise NoSuchCursor(f"no open cursor {about}")
        notice = Notice(text, about, self.extension, notice_level(level))
        self._check()
        self._changed()  # what was queued first goes first
        self._notify(to, notice)

    def spawn(self, coro: Coroutine[Any, Any, object]) -> "asyncio.Task[None]":
        """Run `coro` as a task the driver owns for this extension, and return it. An exception
        in it (not its cancelling) is reported: an `error` `Notice` from this extension to every
        client, `"task failed: Type: msg"`, and its traceback on stderr. The extension goes on.
        The task is the extension's, whichever of its handles spawned it, so a hook may start one
        that outlives it; the driver cancels and awaits it when the extension is stopped, before
        its `stop` runs (at shutdown, and when a reload stops it). Not one of the driver's
        effects: a harness's quiet does not wait for it. On the event loop only (`RuntimeError`
        off it), `ConnectionError` once the driver has stopped or failed; `coro` is closed when
        it is refused."""
        try:
            self._check()
        except BaseException:
            coro.close()
            raise
        return self._wiring.spawn(self.extension, coro)

    def reassemble(self) -> None:
        """This extension's `tools` or `commands` changed (an MCP server listed its tools): the
        driver assembles the tools and commands again from every extension, used from the next
        job it dispatches (a job out keeps the tools it was dispatched with; a call to a tool
        that has gone is `Err("unknown tool: ...")`). Hooks, options and hook order are not
        touched. Clients get `Commands` if the forms changed. `DefinitionError`, with nothing
        changed, if the new set does not fit (two tools of one name)."""
        self._check()
        self._wiring.reassemble()

    async def rest(self, cursor: int) -> Ending | None:
        """Wait until `cursor` is at rest with no effect out, and return how its last step
        ended; `None` if that is not known (it has not stepped since the session was loaded).
        After a `send` to a cursor that was at rest, this is the ending of the step the send
        caused. If the cursor was mid-step, the input waits for that step to end and this may
        return that earlier step's ending with the input still pending: to wait for the step a
        send causes, `rest` first, then `send`, then `rest` again. A cursor held by an open
        question or a gate does not rest, so this waits as long as the cursor is held. Async
        only: a sync tool, which runs on a worker thread, cannot call it. `ValueError` for this
        handle's own cursor: waiting for itself would never end. No cycle between two cursors
        is detected; the user's abort is the way out: when this handle's own cursor is aborted
        (or sent elsewhere) while the wait is out, the wait ends at once and returns
        `Ending.Aborted()`, so a hook, which an abort never cancels, learns it was aborted. The
        cursor waited on is left as it is."""
        self._check()
        self._refuse_own(cursor, "rest", "waiting for itself would never end")
        self._refuse_starting("rest")
        return await self._rest(cursor, self._own)

    def abort(self, cursor: int) -> None:
        """Abort `cursor`'s step as a client's `abort` does: cancel its sample or calls, stop
        its command, decline its open questions, and turn its auto-step off. Safe from a sync
        tool's worker thread: it returns once the event loop has done it. `ValueError` for this
        handle's own cursor: aborting it would cancel this very call."""
        self._check()
        self._refuse_own(cursor, "abort", "aborting itself would cancel this very call")
        self._abort(cursor)

    async def aborted(self) -> None:
        """Wait until this handle's own cursor is aborted or sent elsewhere, and return. An abort
        never cancels a hook, so a hook that waits on something else (a command it runs) races
        this against it to learn of the abort. Nothing else changes: the hook is not cancelled
        and the cursor is left as it is. It never returns if the cursor is not aborted. Async
        only. `ValueError` for a handle that has no cursor."""
        self._check()
        if self._own is None:
            raise ValueError("aborted: this handle has no cursor")
        await self._aborted(self._own)

    async def close_cursor(self, cursor: int) -> None:
        """Close `cursor`: abort its step as `abort` does, wait for it to rest, drop its pending
        items, and close it (D17). It leaves `cursors()` and the clients' views; its id, its last
        node (in `closed()`) and its labels stay, which is what `reopen` restarts from. Anyone
        waiting on it sees the abort. `CursorClosed` if it is already closed. Async only, like
        `rest`. `ValueError` for this handle's own cursor: closing it would wait on itself."""
        self._check()
        self._refuse_own(cursor, "close_cursor", "closing it would wait on itself")
        self._refuse_starting("close_cursor")
        await self._close(cursor)

    def reopen(self, cursor: int) -> int:
        """Open a new cursor at the closed `cursor`'s last node, move each of its labels onto
        it and give it the closed cursor's reference, as this extension. Returns the new id.
        `ValueError` if `cursor` is open, `NoSuchCursor` if it was never opened."""
        self._check()
        return reopened(self._session, cursor, self.open, self.set_label, self.set_reference)

    def set_reference(self, cursor: int, node: int | None) -> None:
        """Set the reference of `cursor` to `node`, or clear it with `None` (D39): the node
        whose walk says what the cursor is, wherever it stands. `CursorClosed` for a closed
        cursor, `NoSuchNode` for a node that is not in the tree."""
        self._check()
        self._writes.set_reference(cursor, node)
        self._changed()

    def reference_walk(self, cursor: int) -> list[Node]:
        """The walk of the reference of `cursor`, root first; empty if it has none."""
        reference = self._session.reference(cursor)
        return [] if reference is None else self._session.tree.walk(reference)

    def _refuse_own(self, cursor: int, call: str, why: str) -> None:
        if cursor == self._own:
            raise ValueError(f"{call}: cursor {cursor} is this handle's own; {why}")

    def _refuse_starting(self, call: str) -> None:
        """A wait inside an extension's `start` would never end: the driver takes no job until
        every `start` has returned."""
        if self._wiring.starting():
            raise ValueError(
                f"{call}: the driver has not started (it is running the extensions' start); "
                "wait from a task instead (spawn)"
            )

    def set_label(self, label: str, cursor: int) -> None:
        """Set `label` on `cursor`; a label set elsewhere moves."""
        self._check()
        self._writes.set_label(label, cursor)
        self._changed()

    def remove_label(self, label: str) -> None:
        """Remove `label`; raises `NoSuchLabel`."""
        self._check()
        self._writes.remove_label(label)
        self._changed()


class NodeHandle(TreeHandle):
    """What a tool hook acts through: the batch's node, bound to its extension.

    The tree handle, plus the batch's node (`id`), the cursor whose batch it is (`cursor_id`),
    and `ask`, which goes to that cursor. Has none of the cursor's own operations.
    """

    id: int
    """The node that holds the batch being run."""
    cursor_id: int
    """The cursor whose batch it is."""

    def __init__(
        self, wiring: "Handles", id: int, cursor: int, extension: str, asker: Asker
    ) -> None:
        super().__init__(wiring, extension, cursor)
        self._asker = asker
        self._options = wiring.options
        self._here = lambda: self.id
        self.id = id
        self.cursor_id = cursor

    @property
    def node(self) -> Node:
        """The `Assistant` node that holds the batch being run."""
        return self.tree.node(self.id)

    def options(self) -> Any:
        """This extension's options at the batch's node (its `options` dataclass); raises
        `ConfigError` if it has none or what is set does not fit."""
        return self._options.at(self.extension, self.id)

    def save_options(self, **changes: object) -> None:
        """`Cursor.save_options`, from a tool hook."""
        self._check()
        self._options.save(self.extension, changes)

    def saved_options(self) -> Mapping[str, object]:
        """`Cursor.saved_options`, from a tool hook."""
        self._check()
        return self._options.saved(self.extension)

    def walk(self) -> list[Node]:
        """The nodes from the root to the batch's node."""
        return self.tree.walk(self.id)

    async def ask(self, text: str, expect: object = str, *, to: str | None = None) -> Any:
        """Ask the batch's cursor's clients `text`, and wait for an answer of type `expect`
        (any hint of the type language; `str` by default). Returns the checked, converted
        answer, or `None` if declined. `to` names the client asked first (`None`: anyone; a
        client that is not connected is the same). The call stays out meanwhile, however long and
        whoever is connected, so the cursor is busy; an abort or go-to declines it (and any asked
        later in that step). A `CursorId` answer of `"new"` opens a cursor at the batch's node."""
        self._check()
        return await _ask(self._asker, self.extension, text, expect, to, lambda: self.open(self.id))


class Cursor(TreeHandle):
    """What a cursor hook acts through: one cursor, bound to its extension.

    The tree handle, plus the cursor's own `move`, `write`, and `set_auto`,
    which core allows only while a cursor hook job is out for the cursor. Once
    the hook coroutine returns (`retire`), they raise `NotInHook`; so does every
    other write and `ask`. Reads still work. Core checks no more than that the
    tree stays valid (no hook edit limits).
    """

    id: int
    """This cursor's id: what `TreeHandle.cursor` and the client calls take."""

    def __init__(self, wiring: "Handles", id: int, extension: str, asker: Asker) -> None:
        super().__init__(wiring, extension, id)
        self._writes = HandleWrites(wiring.session, id)  # the writes ride this hook's phase
        self._asker = asker
        self._show = wiring.show
        self._tools = wiring.tools
        self._options = wiring.options
        self._here = lambda: self.cursor(self.id).at
        self.id = id

    def node(self, id: int | None = None) -> Node:
        """The node `id`, or the node this cursor is on when `id` is `None`."""
        return self.tree.node(self.cursor(self.id).at if id is None else id)

    def walk(self) -> list[Node]:
        """The nodes from the root to the node this cursor is on."""
        return self.tree.walk(self.cursor(self.id).at)

    def options(self) -> Any:
        """This extension's options at the cursor's `at` (its `options` dataclass); raises
        `ConfigError` if it has none or what is set does not fit."""
        return self._options.at(self.extension, self.cursor(self.id).at)

    def options_of(self, extension: str) -> Any:
        """Another extension's options at the cursor's `at`, as `options` reads its own;
        `ConfigError` if it has none (it is not loaded, or declares no `options`)."""
        return self._options.at(extension, self.cursor(self.id).at)

    def models(self) -> tuple[str, ...]:
        """The qualified names of the models the catalog defines, in file order: what
        `set_model` accepts."""
        return self._options.models()

    def tools(self) -> tuple[str, ...]:
        """The names of the driver's tools, the extensions' included, in the order a sample is
        offered them: the names a `pre_sample` hook may put in `Subject.tools`."""
        return self._tools()

    def show(self, text: str | None) -> None:
        """Show `text` on this cursor to every client, as this extension's one line
        (`CursorView.shown`); a later call replaces it, and `None` shows nothing. It is not in the
        log or the scratchpad: it is gone when the session is reloaded, and dropped when the
        cursor closes. `TypeError` for anything else."""
        self._check()
        if text is not None and not isinstance(text, str):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(f"show takes a str or None, not {type(text).__name__}")
        self._show(self.id, self.extension, text)
        self._changed()

    def set_model(self, model: Model) -> int:
        """Write a `Config` node under `at` that sets the branch's `model` (a qualified name)
        and move onto it, as `write` does. `ConfigError` if it is not configured; nothing is
        written then. Returns the new node's id."""
        self._options.check_config(self.cursor(self.id).at, model, {})
        return self.write(Body.Config(model_config(model)))

    def set_options(self, **changes: object) -> int:
        """Write a `Config` node under `at` that sets these options of this extension (JSON
        values) and move onto it, as `write` does: each replaces the walk's earlier value.
        `ConfigError` if the extension has no options, or those that result, folded with the
        walk's, do not fit its options type (a `__post_init__` that raises refuses); nothing is
        written then. Returns the new node's id."""
        extensions = {self.extension: changes}
        self._options.check_config(self.cursor(self.id).at, None, extensions)
        return self.write(Body.Config(model_config(extensions=extensions)))

    def save_options(self, **changes: object) -> None:
        """Write these options of this extension (JSON values) into the user's config file,
        `extensions.<name>` in `<TAU_HOME>/config.json`, and have the driver read it at once. The
        file is every session's and every branch's; `set_options` is this branch's, a node. No node
        is written and nothing moves. The project's config is never written. `ConfigError` if the
        extension has no options, the options that result (the layers, with these) do not fit its
        options type, or the driver was given no user config; nothing is written then.

        The file is read, changed and written back with no `await` in between, so on the event
        loop (a hook, a tool, an async command) saves cannot interleave. It is not safe against
        another τ process saving at the same moment (the last write wins, losing the other's
        change), nor from sync commands that save at once on worker threads."""
        self._check()
        self._options.save(self.extension, changes)

    def saved_options(self) -> Mapping[str, object]:
        """What the user's config file itself sets of this extension's options, as JSON values
        (`{}` if it sets none, or there is no file): the value `save_options` changes, not
        `options()`, which folds the project's layer, the overrides and this branch's nodes in.
        To add to a list option in the file, read it here, not there. `ConfigError` if the
        extension has no options or the driver was given no user config."""
        self._check()
        return self._options.saved(self.extension)

    def move(self, to: int) -> None:
        """Move to `to` at once; later hooks see the new `at`. Raises `NoSuchNode`."""
        self._check()
        self._session.hook_move(self.id, to, self.by, self._now())
        self._changed()

    def write(
        self,
        body: Body,
        delivers: Sequence[int] = (),
        *,
        copied_from: int | None = None,
        derived_from: int | None = None,
    ) -> int:
        """Append `body` under `at` and move onto it, as one record; the
        `delivers` items are removed. Returns the new node's id. `copied_from` and
        `derived_from` as for `TreeHandle.append`."""
        self._check()
        node = self._session.hook_write(
            self.id,
            body,
            list(delivers),
            self.by,
            self._now(),
            copied_from=copied_from,
            derived_from=derived_from,
        )
        self._changed()
        return node

    async def reverse(self, marker: int) -> bool:
        """Have the extension that wrote the undo marker `marker` (D33) reverse what it marks:
        its `async def reverse(self, cursor, marker)` is called with this cursor's handle, bound
        to that extension, and the `UndoMarker`. Returns whether one did: `False` when that
        extension is not loaded or has no `reverse`. The cursor does not move; what `reverse`
        raises is the caller's. `ValueError` if the node is not an undo marker or no extension
        wrote it, `NoSuchNode` if there is no such node."""
        self._check()
        node = self.tree.node(marker)
        found = UndoMarker.of(node.body)
        if found is None or not isinstance(node.by, Author.Extension):
            raise ValueError(f"node {marker} is not an undo marker an extension wrote")
        owner = node.by.name
        reverse = self._wiring.reverser(owner)
        if reverse is None:
            return False
        handle = self._wiring.cursor(self.id, owner)
        try:
            await reverse(handle, found)
        finally:
            handle.retire()
        return True

    def set_auto(self, on: bool) -> None:
        """Turn this cursor's auto-step on or off. Wakes nothing: the step is running.
        Turning it on inside a step that is aborted leaves the cursor at rest."""
        self._check()
        self._session.hook_set_auto(self.id, on)
        self._changed()

    async def ask(self, text: str, expect: object = str, *, to: str | None = None) -> Any:
        """Ask the cursor's clients `text`, and wait for an answer of type `expect` (any hint
        of the type language; `str` by default). Returns the checked, converted answer, or
        `None` if declined. `to` names the client asked first (`None`: anyone; a client that is
        not connected is the same). The hook's job stays out meanwhile, however long and whoever
        is connected, so the cursor is busy; an abort or go-to declines it (and any asked later
        in that step). A `CursorId` answer of `"new"` opens a cursor at the cursor's `at`."""
        self._check()
        return await _ask(
            self._asker,
            self.extension,
            text,
            expect,
            to,
            lambda: self.open(self.cursor(self.id).at),
        )


@dataclass(frozen=True)
class Handles:
    """What the driver wires into every handle it makes: the session, the question call (by
    cursor), the `Notice` call, the clock, `poke` and `changed`, the options, `show`, the tools'
    names, the counts, and what the tree handle adds for an extension's own work (D32 section 4):
    `spawn`, `reassemble` (by extension), the image rule of `send`, and `starting`, whether the
    running code is an extension's `start`; and `reverser`, an extension's `reverse` by name (D33).
    One place that builds them."""

    session: Session
    ask: Callable[..., Awaitable[object]]
    notify: Notify
    now: Now
    poke: Poke
    changed: Changed
    options: OptionsReader
    rest: Rest
    abort: Abort
    close: CursorWait
    show: Show
    tools: Tools
    counts: Counting
    spawn: Spawn
    reassemble: Callable[[], None]
    images: Images
    starting: Callable[[], bool]
    reverser: Reverser
    aborted: CursorWait

    def cursor(self, id: int, extension: str) -> Cursor:
        """The handle of cursor `id` for `extension`."""
        return Cursor(self, id, extension, partial(self.ask, id))

    def node(self, cursor: int, id: int, extension: str) -> NodeHandle:
        """The handle of node `id`, the batch of `cursor`, for `extension`."""
        return NodeHandle(self, id, cursor, extension, partial(self.ask, cursor))

    def tree(self, extension: str) -> TreeHandle:
        """A handle on no cursor or node, for `extension`."""
        return TreeHandle(self, extension)

    def lifecycle(self, extension: str) -> TreeHandle:
        """The tree handle an extension's `start` is handed: live until its `stop` returns."""
        return TreeHandle(self, extension, gone=f"extension {extension!r} is stopped")
