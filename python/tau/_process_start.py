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
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any


async def start_whole[T](
    starting: Coroutine[Any, Any, T], end: Callable[[T], Awaitable[None]]
) -> T:
    """What `starting` (an asyncio subprocess start) started. Cancelled meanwhile, the start
    still completes, `end` ends what it started (its whole process group), and the cancellation
    is raised; a start that failed (`OSError`) started nothing, and there is nothing to end. The
    start's own failures are raised as they are."""
    start = asyncio.ensure_future(starting)
    try:
        return await asyncio.shield(start)
    except asyncio.CancelledError as cancelled:
        try:
            began = await asyncio.shield(start)
        except OSError:
            raise cancelled from None
        await end(began)
        raise
