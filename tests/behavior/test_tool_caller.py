"""`ToolCaller` (D35 section 1): a tool calls the other tools of its step, each through its hooks.

A function tool takes one by annotation. Its calls run `pre_tool`, the tool and `pre_result` as
the model's calls do, and answer the calling tool; nothing is written for them."""

import json
from pathlib import Path

import pytest
from fakes import FakeProvider, FakeTool, Gate, Reply
from harness import Harness, build, say, scenario

from tau import (
    Body,
    CallDraft,
    Cursor,
    DefinitionError,
    Live,
    NodeHandle,
    NotInHook,
    Outcome,
    Part,
    Progress,
    Stop,
    Subject,
    ToolCaller,
    ToolProgress,
)


def calling(tool: str, **args: object) -> Reply:
    return Reply([Part.Call("c1", tool, json.dumps(args))], Stop.Tools)


def outcome_of(h: Harness) -> Outcome:
    results = next(b for b in reversed(h.bodies()) if isinstance(b, Body.Results))
    return results.outcomes[0][1]


async def twice(call: ToolCaller, text: str) -> str:
    """Call `echo` two times and join what it answers."""
    first = await call("echo", json.dumps({"text": text}))
    second = await call("echo", json.dumps({"text": text.upper()}))
    assert isinstance(first, Outcome.Ok)
    assert isinstance(second, Outcome.Ok)
    return f"{first.value}+{second.value}"


def echo(text: str) -> str:
    """Say `text` back."""
    return f"<{text}>"


class Watch:
    """Records each tool call its hooks see, and can refuse or rewrite one."""

    name = "watch"

    def __init__(self, refuse: str | None = None) -> None:
        self.seen: list[tuple[str, str, str]] = []
        self.results: list[tuple[str, Outcome | None]] = []
        self._refuse = refuse

    async def pre_tool(self, node: NodeHandle, call: CallDraft) -> str | None:
        self.seen.append((call.id, call.tool, call.args_raw))
        return "no" if call.tool == self._refuse else None

    async def pre_result(self, node: NodeHandle, call: CallDraft) -> str | None:
        self.results.append((call.id, call.outcome))
        return None


@scenario
async def test_a_tool_calls_other_tools_through_their_hooks(tmp_path: Path) -> None:
    watch = Watch()
    provider = FakeProvider([calling("twice", text="a"), say("done")])
    h = await Harness.create(tmp_path, provider=provider, tools=[twice, echo], extensions=[watch])
    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Ok("<a>+<A>")
    assert watch.seen == [
        ("c1", "twice", '{"text": "a"}'),
        ("c1/1", "echo", '{"text": "a"}'),
        ("c1/2", "echo", '{"text": "A"}'),
    ]
    assert [r for r, _ in watch.results] == ["c1/1", "c1/2", "c1"]
    # Nothing is written for the calls within: one Results, one outcome.
    results = [b for b in h.bodies() if isinstance(b, Body.Results)]
    assert [len(r.outcomes) for r in results] == [1]
    await h.close()


@scenario
async def test_a_hook_that_refuses_a_call_within_answers_it_an_error(tmp_path: Path) -> None:
    async def tries(call: ToolCaller) -> str:
        """Call `echo` and say what came back."""
        return repr(await call("echo", '{"text": "a"}'))

    provider = FakeProvider([calling("tries"), say("done")])
    h = await Harness.create(
        tmp_path, provider=provider, tools=[tries, echo], extensions=[Watch(refuse="echo")]
    )
    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Ok(repr(Outcome.Err("no")))
    await h.close()


@scenario
async def test_it_lists_what_it_can_call_and_refuses_the_rest(tmp_path: Path) -> None:
    async def lists(call: ToolCaller) -> str:
        """Say what can be called, and try what cannot."""
        names = ",".join(t.name for t in call.tools)
        hidden = await call("hidden", "{}")
        missing = await call("nothing", "{}")
        return "\n".join([names, repr(hidden), repr(missing)])

    class Narrow:
        name = "narrow"

        async def pre_sample(self, cursor: Cursor, subject: Subject) -> str | None:
            subject.tools = ("lists", "echo")
            return None

    provider = FakeProvider([calling("lists"), say("done")])
    h = await Harness.create(
        tmp_path,
        provider=provider,
        tools=[lists, echo, FakeTool("hidden", "x")],
        extensions=[Narrow()],
    )
    await h.send("go")
    await h.settle()
    outcome = outcome_of(h)
    assert isinstance(outcome, Outcome.Ok)
    assert outcome.value.split("\n") == [
        "lists,echo",
        repr(Outcome.Err("tool not offered: hidden")),
        repr(Outcome.Err("unknown tool: nothing")),
    ]
    await h.close()


@scenario
async def test_an_abort_interrupts_the_call_within(tmp_path: Path) -> None:
    gate = Gate()
    seen: list[Outcome] = []

    async def waits(call: ToolCaller) -> str:
        """Call the slow tool."""
        try:
            seen.append(await call("slow", "{}"))
        finally:
            seen.append(await call("slow", "{}"))
        return "unreachable"

    provider = FakeProvider([calling("waits"), say("done")])
    h = await Harness.create(
        tmp_path, provider=provider, tools=[waits, FakeTool("slow", "x", gate)]
    )
    await h.send("go")
    await h.until(lambda: gate.held == 1)
    await h.abort()
    await h.settle()
    assert outcome_of(h) == Outcome.Interrupted()
    assert seen == [Outcome.Interrupted()]
    await h.close()


@scenario
async def test_progress_of_a_call_within_is_shown_as_the_callers(tmp_path: Path) -> None:
    async def outer(call: ToolCaller) -> str:
        """Call the tool that reports progress."""
        await call("inner", "{}")
        return "ok"

    def inner(progress: Progress) -> str:
        """Report progress."""
        progress("halfway")
        return "ok"

    provider = FakeProvider([calling("outer"), say("done")])
    h = await Harness.create(tmp_path, provider=provider, tools=[outer, inner])
    stream = await h.connect("watcher", watching=[h.cursor])
    await h.send("go")
    await h.settle()
    async for event in stream:
        if isinstance(event, Live) and isinstance(event.delta, ToolProgress):
            assert (event.delta.call_id, event.delta.text) == ("c1", "halfway")
            break
    await h.close()


@scenario
async def test_a_caller_kept_past_its_call_is_dead(tmp_path: Path) -> None:
    kept: list[ToolCaller] = []

    async def keeps(call: ToolCaller) -> str:
        """Keep the caller."""
        kept.append(call)
        return "ok"

    provider = FakeProvider([calling("keeps"), say("done")])
    h = await Harness.create(tmp_path, provider=provider, tools=[keeps, echo])
    await h.send("go")
    await h.settle()
    with pytest.raises(NotInHook):
        await kept[0]("echo", '{"text": "a"}')
    await h.close()


def test_a_command_cannot_take_one() -> None:
    class Bad:
        name = "bad"

        def __init__(self) -> None:
            self.commands = (self.run,)

        async def run(self, call: ToolCaller) -> str:
            """A command that asks for a ToolCaller."""
            return "no"

    with pytest.raises(DefinitionError, match="only a tool takes one"):
        build([Bad()])


@scenario
async def test_a_tool_can_call_itself(tmp_path: Path) -> None:
    async def countdown(call: ToolCaller, n: int) -> str:
        """Count down to zero through itself."""
        if n == 0:
            return "0"
        below = await call("countdown", json.dumps({"n": n - 1}))
        assert isinstance(below, Outcome.Ok)
        return f"{n} {below.value}"

    provider = FakeProvider([calling("countdown", n=2), say("done")])
    h = await Harness.create(tmp_path, provider=provider, tools=[countdown])
    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Ok("2 1 0")
    await h.close()
