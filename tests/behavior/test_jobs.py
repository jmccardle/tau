"""Background jobs (D36): the `background` argument of every tool, and the built-in `Jobs`.

A call made with `background` true answers at once with a job's name, and runs on a cursor of
its own whose sample the extension answers: no model is asked. What it answered is sent to the
cursor that asked."""

import json
from pathlib import Path

import pytest
from fakes import FakeProvider, FakeTool, Gate, Reply
from harness import Harness, say, scenario

from tau import (
    Agents,
    Body,
    CallDraft,
    CodeMode,
    DefinitionError,
    Jobs,
    Node,
    NodeHandle,
    Outcome,
    Part,
    Stop,
)


def call(tool: str, id: str = "c1", **args: object) -> Part:
    return Part.Call(id, tool, json.dumps(args))


def asks(*calls: Part) -> Reply:
    return Reply(list(calls), Stop.Tools)


def shout(text: str) -> str:
    """Upper-case `text`."""
    return text.upper()


def outcomes(bodies: list[Body]) -> list[Outcome]:
    found = (b for b in bodies if isinstance(b, Body.Results))
    return [outcome for results in found for _, outcome, _ in results.outcomes]


def users(h: Harness) -> list[str]:
    return [b.text for b in h.bodies() if isinstance(b, Body.User)]


def replies(h: Harness) -> list[str]:
    """The text of each reply on the main cursor's walk that is not a batch."""
    found = (b for b in h.bodies() if isinstance(b, Body.Assistant))
    return [
        "".join(p.text for p in b.parts if isinstance(p, Part.Text))
        for b in found
        if b.stop != Stop.Tools
    ]


def below(h: Harness, node: int) -> list[Body]:
    """The bodies of the line of nodes under `node` (a job's walk, after its `job` node)."""
    line: list[Body] = []
    tree = h.session.tree
    walked = [c for c in tree.children(node) if not _custom(tree.node(c).body)]
    while walked:
        made = tree.node(walked[0])
        line.append(made.body)
        walked = [c for c in tree.children(made.id) if not _custom(tree.node(c).body)]
    return line


def _custom(body: Body) -> bool:
    return isinstance(body, Body.Custom)


def customs(h: Harness, kind: str) -> list[Node]:
    return [n for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == kind]


@scenario
async def test_a_background_call_answers_a_job_and_its_result_comes_as_a_message(
    tmp_path: Path,
) -> None:
    provider = FakeProvider(
        [asks(call("shout", text="a", background=True)), say("started"), say("got it")]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[shout], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    (first,) = outcomes(h.bodies())
    assert isinstance(first, Outcome.Ok)
    assert first.value.startswith("job:0:1 started")
    assert users(h) == ["go", "[job:0:1] shout finished:\nA"]
    assert replies(h) == ["started", "got it"]
    assert len(provider.requests) == 3, "the job's cursor asked no model"
    await h.close()


@scenario
async def test_a_job_runs_its_call_on_a_cursor_of_its_own_which_is_then_closed(
    tmp_path: Path,
) -> None:
    provider = FakeProvider(
        [asks(call("shout", text="a", background=True)), say("started"), say("got it")]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[shout], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    (job,) = customs(h, "job")
    (done,) = customs(h, "job_done")
    assert json.loads(job.body.data) == {  # pyright: ignore[reportAttributeAccessIssue]
        "tool": "shout",
        "args_raw": '{"text": "a"}',
        "by": 0,
        "label": "job:0:1",
    }
    assert done.parent == job.id
    sent, batch, results = below(h, job.id)
    assert isinstance(sent, Body.User)
    assert batch == Body.Assistant(
        [Part.Call(f"job{job.id}", "shout", '{"text": "a"}')], Stop.Tools
    )
    assert outcomes([results]) == [Outcome.Ok("A")]
    assert h.session.cursors() == [h.cursor], "the job's cursor is closed"
    assert h.session.label("job:0:1") != h.cursor
    await h.close()


@scenario
async def test_background_false_runs_the_call_in_its_batch(tmp_path: Path) -> None:
    provider = FakeProvider([asks(call("shout", text="a", background=False)), say("done")])
    h = await Harness.create(tmp_path, provider=provider, tools=[shout], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    assert outcomes(h.bodies()) == [Outcome.Ok("A")]
    assert customs(h, "job") == []
    await h.close()


@scenario
async def test_every_tool_but_its_own_is_shown_the_argument(tmp_path: Path) -> None:
    fake = FakeTool("fake", "ok")
    provider = FakeProvider([say("hi")])
    h = await Harness.create(tmp_path, provider=provider, tools=[shout, fake], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    shown = {
        t.name: "background" in json.dumps(t.parameters.get("properties", {}))
        for t in provider.requests[0].tools
    }
    assert shown == {
        "shout": True,
        "fake": True,
        "jobs": False,
        "cancel": False,
        "sleep": False,
        "send": False,
    }
    await h.close()


@scenario
async def test_a_tool_that_has_the_argument_already_is_refused(tmp_path: Path) -> None:
    def mine(background: bool) -> str:
        """A tool with its own."""
        return str(background)

    with pytest.raises(DefinitionError, match="already has an argument 'background'"):
        await Harness.create(tmp_path, provider=FakeProvider([]), tools=[mine], extensions=[Jobs()])


class Guard:
    """Refuses `shout` where `refuse(node)` says so, and notes each cursor it judged on."""

    name = "guard"

    def __init__(self, refuse_on_main: bool) -> None:
        self._main = refuse_on_main
        self.judged: list[int] = []

    async def pre_tool(self, node: NodeHandle, call: CallDraft) -> str | None:
        if call.tool != "shout":
            return None
        self.judged.append(node.cursor_id)
        return "no shouting" if (node.cursor_id == 0) == self._main else None


@scenario
async def test_a_call_a_guard_refuses_starts_no_job(tmp_path: Path) -> None:
    provider = FakeProvider([asks(call("shout", text="a", background=True)), say("done")])
    h = await Harness.create(
        tmp_path, provider=provider, tools=[shout], extensions=[Jobs(), Guard(True)]
    )
    await h.send("go")
    await h.settle()
    assert outcomes(h.bodies()) == [Outcome.Err("no shouting")]
    assert customs(h, "job") == []
    await h.close()


@scenario
async def test_a_guard_judges_the_call_again_on_the_jobs_cursor(tmp_path: Path) -> None:
    guard = Guard(False)
    provider = FakeProvider(
        [asks(call("shout", text="a", background=True)), say("started"), say("oh")]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[shout], extensions=[Jobs(), guard])
    await h.send("go")
    await h.settle()
    assert len(guard.judged) == 2
    assert guard.judged[0] == 0
    assert guard.judged[1] != 0
    assert users(h)[1] == "[job:0:1] shout failed:\nno shouting"
    await h.close()


@scenario
async def test_jobs_lists_a_running_job_and_cancel_ends_it_without_a_message(
    tmp_path: Path,
) -> None:
    slow = FakeTool("slow", "never", gate=Gate())
    provider = FakeProvider(
        [
            asks(call("slow", background=True)),
            asks(call("jobs", "c2")),
            asks(call("cancel", "c3", job="job:0:1")),
            asks(call("jobs", "c4")),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    _, listed, cancelled, after = outcomes(h.bodies())
    assert listed == Outcome.Ok("job:0:1  running  started by cursor 0  slow: {}")
    assert cancelled == Outcome.Ok("job:0:1 cancelled")
    assert after == Outcome.Ok("no background jobs are running")
    assert users(h) == ["go"]
    assert h.session.cursors() == [h.cursor]
    await h.close()


@scenario
async def test_cancel_of_no_job_names_the_running_ones(tmp_path: Path) -> None:
    provider = FakeProvider([asks(call("cancel", job="job:0:9")), say("done")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    assert outcomes(h.bodies()) == [
        Outcome.Err("there is no running job 'job:0:9' (running: none)")
    ]
    await h.close()


@scenario
async def test_send_with_no_parent_says_so_and_names_the_open_cursors(tmp_path: Path) -> None:
    provider = FakeProvider([asks(call("send", text="hi")), say("done")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    assert outcomes(h.bodies()) == [
        Outcome.Err(
            "this cursor has no parent to send to (no job or agent started it): "
            "name a cursor with to (open: none)"
        )
    ]
    await h.close()


@scenario
async def test_send_to_a_cursor_that_is_not_open_or_is_the_sender_is_an_error(
    tmp_path: Path,
) -> None:
    provider = FakeProvider(
        [asks(call("send", text="hi", to=7), call("send", "c2", text="hi", to=0)), say("done")]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    assert outcomes(h.bodies()) == [
        Outcome.Err("cursor 7 is not open (open: none)"),
        Outcome.Err("cursor 0 is this cursor: say it in your reply"),
    ]
    await h.close()


@scenario
async def test_a_sub_agent_sends_to_its_parent_by_default(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            asks(call("agent", task="look")),
            asks(call("send", "a1", text="halfway")),
            say("found it"),
            say("thanks"),
            say("noted"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[Agents(), Jobs()])
    await h.send("go")
    await h.settle()
    assert "[agent:0:1] halfway" in users(h)
    assert Outcome.Ok("sent to cursor 0") in outcomes([n.body for n in h.nodes()])
    await h.close()


# with code mode: a job that is a script


def script(source: str, id: str = "c1", **more: object) -> Reply:
    return asks(call("code", id, source=source, **more))


WATCH = """
seen = []
for n in range(3):
    seen.append(shout("tick" + str(n)))
    if n == 1:
        send("halfway: " + seen[-1])
    sleep(0.001)
", ".join(seen)
"""


@scenario
async def test_a_script_in_the_background_loops_sleeps_and_sends_with_no_model_call(
    tmp_path: Path,
) -> None:
    provider = FakeProvider(
        [script(WATCH, background=True), say("started"), say("noted"), say("all done")]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[shout], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    assert users(h) == [
        "go",
        "[job:0:1] halfway: TICK1",
        "[job:0:1] code finished:\nTICK0, TICK1, TICK2",
    ]
    assert len(provider.requests) == 4
    await h.close()


@scenario
async def test_a_background_script_starts_with_the_variables_and_leaves_none(
    tmp_path: Path,
) -> None:
    provider = FakeProvider(
        [
            script("base = 40"),
            script("base = base + 2\nmine = 1\nbase", "c2", background=True),
            say("started"),
            script("base, 'mine' in dir()", "c3"),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    assert users(h)[1] == "[job:0:1] code finished:\n42"
    assert outcomes(h.bodies())[-1] == Outcome.Ok("(40, False)")
    await h.close()


@scenario
async def test_a_script_starts_a_job_with_the_argument_and_reads_its_name(tmp_path: Path) -> None:
    provider = FakeProvider(
        [script('shout("a", background=True).split()[0]'), say("started"), say("got it")]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[shout], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    assert outcomes(h.bodies()) == [Outcome.Ok("job:0:1")]
    assert users(h)[1] == "[job:0:1] shout finished:\nA"
    await h.close()


@scenario
async def test_a_job_cannot_start_another(tmp_path: Path) -> None:
    provider = FakeProvider(
        [script('shout("a", background=True)', background=True), say("started"), say("oh")]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[shout], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    assert users(h)[1].startswith(
        "[job:0:1] code failed:\nToolError: a background job cannot start another"
    )
    assert len(customs(h, "job")) == 1
    await h.close()


@scenario
async def test_cancel_stops_a_script_that_loops_for_ever(tmp_path: Path) -> None:
    mark = FakeTool("mark", "marked")
    gate = Gate()
    provider = FakeProvider(
        [
            script("mark()\nwhile True:\n    sleep(0.001)", background=True),
            Reply([call("cancel", "c2", job="job:0:1")], Stop.Tools, gate=gate),
            say("done"),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[mark], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.until(lambda: len(mark.calls) == 1)
    gate.release()
    await h.settle()
    assert outcomes(h.bodies())[-1] == Outcome.Ok("job:0:1 cancelled")
    assert h.session.cursors() == [h.cursor]
    await h.close()  # and the worker thread has ended, or closing would wait for it for ever


@scenario
async def test_parent_in_a_script_is_the_cursor_that_started_the_job_and_none_elsewhere(
    tmp_path: Path,
) -> None:
    provider = FakeProvider(
        [
            script("parent is None"),
            script('send("to " + str(parent), to=parent)', "c2", background=True),
            say("started"),
            say("noted"),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    assert outcomes(h.bodies())[0] == Outcome.Ok("True")
    assert users(h)[1:] == ["[job:0:1] to 0", "[job:0:1] code finished:\nsent to cursor 0"]
    await h.close()
