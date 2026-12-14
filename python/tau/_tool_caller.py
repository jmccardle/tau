"""`ToolCaller`: how a tool calls the other tools of its step (D35 section 1).

A tool made from a function takes one by annotation, as it takes a `Progress`. Each call it makes
is a call of the batch in every way but one: it runs the same `pre_tool` hooks, the tool, and the
same `pre_result` hooks, so what guards a tool the model calls guards it here too; but its outcome
goes back to the calling tool and is written nowhere. Recording it is the caller's business.

What a caller can call is its **reach** (D40, proposed): the tools the sample that made the
running call was offered. `within(names)` narrows it, for code that must reach less than the call
that runs it (a script's hook, `tau._code_hooks`).
"""

from collections.abc import Awaitable, Callable, Collection, Sequence

from tau._core import NotInHook, Outcome
from tau._protocols import Tool


class ToolCaller:
    """Calls the tools the running tool's step was offered, each through its tool hooks.

    `tools` are the ones it can call: those offered to the sample that made the running call (all
    the driver has, when that is not known), the running tool among them: whether it may run
    within itself is its own to say (`code` does only in the background). A call of any other
    name answers as the driver answers the model: `Err("tool not offered: X")` or
    `Err("unknown tool: X")`. `call(tool, args_raw, reach)` runs one, `reach` being the names
    of `tools`. The caller dies with its call: afterwards a call raises `NotInHook`.
    """

    def __init__(
        self,
        tools: Sequence[Tool],
        call: Callable[[str, str, tuple[str, ...]], Awaitable[Outcome]],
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
        self._check()
        return await self._call(tool, args_raw, tuple(t.name for t in self._tools))

    def within(self, names: Collection[str]) -> "ToolCaller":
        """A caller of those of its tools that `names` names, which dies with this one: a call
        of one of the others answers `Err("tool not offered: X")`, and a tool it calls that takes
        a `ToolCaller` reaches no more."""

        async def call(tool: str, args_raw: str, reach: tuple[str, ...]) -> Outcome:
            self._check()
            return await self._call(tool, args_raw, reach)

        return ToolCaller(tuple(t for t in self._tools if t.name in names), call)

    def retire(self) -> None:
        """Called by the driver when the tool returns: the caller is dead."""
        self._live = False

    def _check(self) -> None:
        if not self._live:
            raise NotInHook("the tool this ToolCaller was given to has returned")
