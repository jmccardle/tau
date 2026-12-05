"""Starting a process that leads a session of its own, so that a cancellation never ends it
alone.

asyncio starts the process, then connects its pipes over several turns of the loop, and the
process runs meanwhile: it may already have started children of its own. A cancellation in
that time has asyncio clean up alone, which kills the process by its pid (SIGKILL), not its
group, and leaves what it started running; on Python 3.12 it then also waits for pipes that
those children hold open. `start_whole` lets the start complete and hands what it started to the
caller's own way of ending it, the one a cancellation after the start takes.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any


async def start_whole[T](
    starting: Coroutine[Any, Any, T], end: Callable[[T], Awaitable[None]]
) -> T:
    """What `starting` (an asyncio subprocess start) started. Cancelled meanwhile, the start
    still completes, `end` ends what it started (its whole process group), and the cancellation
    is raised; further cancellations meanwhile interrupt neither. A start that failed started
    nothing (asyncio has cleaned up after it), and there is nothing to end: the cancellation is
    raised all the same, with the start's error as its cause. Not cancelled, the start's own
    failures are raised as they are."""
    start = asyncio.ensure_future(starting)
    try:
        return await asyncio.shield(start)
    except asyncio.CancelledError as cancelled:
        await finish(start)
        if start.cancelled():
            raise
        if (failed := start.exception()) is not None:
            raise cancelled from failed
        ending = asyncio.ensure_future(end(start.result()))
        await finish(ending)
        if not ending.cancelled() and (failed := ending.exception()) is not None:
            raise cancelled from failed
        raise


async def finish(task: "asyncio.Future[Any]") -> None:
    """Wait until `task` is done, through every cancellation of the caller meanwhile: `task` is
    not cancelled by them, and the wait goes on. Only for the cleanup in an `except` that raises
    again, so that the cancellation it is cleaning up after is raised in the end; the ones caught
    here were asked for after it, and `Task.cancelling` still counts them all. Its outcome is the
    caller's to read (`task.exception()`)."""
    while not task.done():
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait((task,))
