"""`ToolCaller`: how a tool calls the other tools of its step (D35 section 1).

A tool made from a function takes one by annotation, as it takes a `Progress`. Each call it makes
is a call of the batch in every way but one: it runs the same `pre_tool` hooks, the tool, and the
same `pre_result` hooks, so what guards a tool the model calls guards it here too; but its outcome
goes back to the calling tool and is written nowhere. Recording it is the caller's business.
"""

from collections.abc import Awaitable, Callable, Sequence

from tau._core import NotInHook, Outcome
from tau._protocols import Tool


class ToolCaller:
    """Calls the tools the running tool's step was offered, each through its tool hooks.

    `tools` are the ones it can call: those offered to the sample that made the running call (all
    the driver has, when that is not known), the running tool among them: whether it may run
    within itself is its own to say (`code` does only in the background). A call of any other
    name answers as the driver answers the model: `Err("tool not offered: X")` or
    `Err("unknown tool: X")`. The caller dies with its call: afterwards a call raises
    `NotInHook`.
    """

    def __init__(
        self, tools: Sequence[Tool], call: Callable[[str, str], Awaitable[Outcome]]
    ) -> None:
        self._tools = tuple(tools)
        self._call = call
        self._live = True

    @property
    def tools(self) -> tuple[Tool, ...]:
        """The tools it can call, in the driver's order."""
        return self._tools

    async def __call__(self, tool: str, args_raw: str) -> Outcome:
        """Run `tool` with `args_raw` (the arguments as JSON text) and return its outcome:
        `Ok`, `Err`, or `Interrupted` once the running call is aborted. The call's id, for the
        hooks and a tool that takes one, is the running call's id, `/`, and a count from 1."""
        if not self._live:
            raise NotInHook("the tool this ToolCaller was given to has returned")
        return await self._call(tool, args_raw)

    def retire(self) -> None:
        """Called by the driver when the tool returns: the caller is dead."""
        self._live = False
