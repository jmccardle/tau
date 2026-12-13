"""An extension's lifecycle hooks (D32 section 4, proposed, pending John): what happened to a
cursor or to the session, told between steps.

The cursor hooks (`on_open`, `on_reopen`, `on_close`, `on_abort`) are **due** when the driver
sees the event, and run one at a time, in the order they fell due, each extension's in load
order, on a task of their own: never inside a step, and never holding up the call that caused
them. Opens and closes are seen at one place, where the hub publishes what changed (`Hub.sync`):
a cursor is opened once the hub has seen it open or closed for the first time, and closed once it
has seen it closed, whoever opened or closed it. A reopen is an open, then `on_reopen` once the
labels and the reference have moved. An abort of a cursor at rest is due at once; of a busy one
once it is at rest with no effect out. The abort inside a close is not one: `on_close` tells it.

The session hooks run in the driver's own order of things: `session_new` once every `start` has
returned, as a `start` runs (`Lifecycle.session_new`: the driver's start fails if it does),
`session_reload` once a reload has started its new extensions and released dispatching,
`session_close` at shutdown, once every task is cancelled, before the `stop`s (reverse load
order).

Each is handed a tree handle bound to its extension, retired when it returns. A hook that raises
or outlives the extension's stop timeout is reported as a `stop` is (stderr, and an `error`
`Notice`), and the next one runs; `session_new` is given the start timeout and fails as a `start`
does. Nothing is due once the driver has failed or stopped.
"""

import asyncio
import contextvars
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from typing import Any, cast

from tau._core import CursorClosed
from tau._handles import TreeHandle
from tau._lifecycle import STOP_TIMEOUT, Timeouts
from tau._protocols import Extension

_Hook = Callable[..., Coroutine[Any, Any, object]]


class LifecycleHooks:
    """The lifecycle hooks of the driver's `extensions` (the set it runs now). `handle(name)`
    makes the tree handle a hook is given; `report(extension, what, error, seconds)` reports a
    failure as a `stop`'s is; `rest(cursor)` waits until a cursor is at rest with no effect out,
    and `resting(cursor)` says whether it is (or is closed); `live()` whether the driver neither
    failed nor stopped; `spawn(coro)` runs a task of the driver's, which its stop cancels."""

    def __init__(  # noqa: PLR0913 - what the hooks need of the driver
        self,
        extensions: Callable[[], Sequence[Extension]],
        handle: Callable[[str], TreeHandle],
        timeouts: Timeouts,
        report: Callable[[str, str, BaseException, float], None],
        *,
        rest: Callable[[int], Awaitable[None]],
        resting: Callable[[int], bool],
        live: Callable[[], bool],
        spawn: Callable[[Coroutine[Any, Any, None]], None],
    ) -> None:
        self._extensions = extensions
        self._handle = handle
        self._timeouts = timeouts
        self._report = report
        self._rest = rest
        self._resting = resting
        self._live = live
        self._spawn = spawn
        self._due: deque[tuple[str, tuple[int, ...]]] = deque()
        self._running = False  # a task runs what is due, or is about to
        self._aborts: Counter[int] = Counter()  # busy cursors aborted: due once at rest

    def pending(self) -> bool:
        """Whether a cursor hook is due or running, or an abort waits on a cursor that is at rest
        (it is about to be due): what a harness's quiet waits for."""
        return self._running or any(self._resting(c) for c in self._aborts)

    # What falls due

    def saw(self, opened: Sequence[int], closed: Sequence[int]) -> None:
        """The hub saw these cursors opened, then these closed: `on_open`, then `on_close`."""
        for cursor in opened:
            self._fall_due("on_open", cursor)
        for cursor in closed:
            self._fall_due("on_close", cursor)

    def reopened(self, cursor: int, closed: int) -> None:
        """`cursor` reopens `closed`: it has its labels and its reference now."""
        self._fall_due("on_reopen", cursor, closed)

    def aborted(self, cursor: int, busy: bool) -> None:
        """`cursor` was aborted (not by a close); `busy` if it was busy then: `on_abort` once it
        is at rest with no effect out."""
        if not self._live() or not self._wanted("on_abort"):
            return
        if not busy:
            self._fall_due("on_abort", cursor)
            return
        self._aborts[cursor] += 1
        self._start(self._after_rest(cursor))

    async def _after_rest(self, cursor: int) -> None:
        try:
            await self._rest(cursor)
        except CursorClosed:  # closed as it came to rest: the abort happened all the same
            pass
        except ConnectionError:  # the driver failed or stopped: nothing is due any more
            return
        finally:
            self._aborts[cursor] -= 1
            if not self._aborts[cursor]:
                del self._aborts[cursor]
        self._fall_due("on_abort", cursor)

    def _wanted(self, point: str) -> bool:
        return any(getattr(e, point, None) is not None for e in self._extensions())

    def _fall_due(self, point: str, *args: int) -> None:
        if not self._live() or not self._wanted(point):
            return
        self._due.append((point, args))
        if not self._running:
            self._running = True
            self._start(self._run())

    def _start(self, coro: Coroutine[Any, Any, None]) -> None:
        """Run `coro` as the driver's task, from the next turn of the loop and in a context of
        its own: the hub calls `saw` in the middle of publishing, perhaps inside an effect (a
        hook's write), and neither is the hooks' to share."""
        loop = asyncio.get_running_loop()
        loop.call_soon(self._spawn, coro, context=contextvars.Context())

    async def _run(self) -> None:
        try:
            while self._due and self._live():
                point, args = self._due.popleft()
                for ext in self._extensions():
                    await self._call(ext, point, args)
        finally:
            self._due.clear()
            self._running = False

    # The session's

    async def session(self, point: str, extensions: Sequence[Extension]) -> None:
        """`session_reload` or `session_close` of each of `extensions`, in that order; one that
        fails is reported and the next runs."""
        for ext in extensions:
            await self._call(ext, point, ())

    async def _call(self, ext: Extension, point: str, args: tuple[int, ...]) -> None:
        hook = cast("_Hook | None", getattr(ext, point, None))
        if hook is None:
            return
        seconds = self._timeouts(ext.name)[1] or STOP_TIMEOUT
        handle = self._handle(ext.name)
        try:
            async with asyncio.timeout(seconds):
                await hook(handle, *args)
        except Exception as e:
            self._report(ext.name, f"{point} failed", e, seconds)
        finally:
            handle.retire()
