"""The edges of background jobs (D36), script hooks (D37) and the parent index (TAU-f coverage):
the arguments `background` refuses, the ways a job's step ends, what a job's cursor does when it
is opened again, aborted or sent a message, and a node of a kind the extension wrote that is
malformed."""

import json
from pathlib import Path

import pytest
from fakes import FakeProvider, FakeTool, Gate, Reply
from harness import Harness, say, scenario

from tau import Body, CodeMode, Config, Ending, Jobs, NodeHandle, Outcome, Part, Stop


def call(tool: str, id: str = "c1", **args: object) -> Part:
    return Part.Call(id, tool, json.dumps(args))


def asks(*calls: Part) -> Reply:
    return Reply(list(calls), Stop.Tools)


def script(source: str, id: str = "c1", **more: object) -> Reply:
    return asks(call("code", id, source=source, **more))


def shout(text: str) -> str:
    """Upper-case `text`."""
    return text.upper()


def let_go(tool: FakeTool) -> None:
    """Open the gate a tool waits at."""
    assert tool.gate is not None
    tool.gate.release()


def outcomes(bodies: list[Body]) -> list[Outcome]:
    found = (b for b in bodies if isinstance(b, Body.Results))
    return [outcome for results in found for _, outcome, _ in results.outcomes]


def users(h: Harness) -> list[str]:
    return [b.text for b in h.bodies() if isinstance(b, Body.User)]


class Planter:
    """An extension whose tool hangs a `Custom` node of `kind` and makes it a cursor's reference
    (D39): its own cursor's, in a configuration branch it starts with an unset `Config`, or for a
    `job` node (an event) a new labelled cursor's."""

    name = "planter"

    def __init__(self, kind: str, data: str) -> None:
        self.kind, self.data = kind, data
        self.tools = (self.plant_node,)

    async def plant_node(self, node: NodeHandle) -> str:
        """Hang a node, and open a cursor on it if it is a `job` node. On the loop, not in a
        thread, so the new cursor cannot step before its label, reference and message are set."""
        if self.kind != "job":
            branch = node.append(node.id, Body.Config(Config(None)))
            planted = node.append(branch, Body.Custom(self.kind, self.data))
            node.set_reference(node.cursor_id, planted)
            return str(planted)
        at = node.append(node.walk()[1].id, Body.Custom(self.kind, self.data))
        cursor = node.open(at)
        node.set_label("job:0:9", cursor)  # a cursor that is a job: any other is not read as one
        node.set_reference(cursor, at)
        node.send(cursor, "run")
        return f"cursor {cursor}"


# the arguments `background` takes


@scenario
async def test_background_that_is_not_a_boolean_is_refused_and_starts_no_job(
    tmp_path: Path,
) -> None:
    provider = FakeProvider([asks(call("shout", text="a", background="yes")), say("ok")])
    h = await Harness.create(tmp_path, provider=provider, tools=[shout], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    assert outcomes(h.bodies()) == [Outcome.Err("background is true or false, not 'yes'")]
    assert h.session.cursors() == [h.cursor]
    await h.close()


@scenario
async def test_arguments_that_are_not_json_are_the_tools_to_refuse(tmp_path: Path) -> None:
    provider = FakeProvider([asks(Part.Call("c1", "shout", "not json")), say("ok")])
    h = await Harness.create(tmp_path, provider=provider, tools=[shout], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    (outcome,) = outcomes(h.bodies())
    assert isinstance(outcome, Outcome.Err)
    assert h.session.cursors() == [h.cursor]
    await h.close()


@scenario
async def test_arguments_that_are_a_list_are_the_tools_to_refuse(tmp_path: Path) -> None:
    provider = FakeProvider([asks(Part.Call("c1", "shout", "[1]")), say("ok")])
    h = await Harness.create(tmp_path, provider=provider, tools=[shout], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    (outcome,) = outcomes(h.bodies())
    assert isinstance(outcome, Outcome.Err)
    await h.close()


# the tools


@pytest.mark.parametrize("seconds", [-1, 3601])
@scenario
async def test_sleep_outside_its_range_is_an_error(tmp_path: Path, seconds: float) -> None:
    provider = FakeProvider([asks(call("sleep", seconds=seconds)), say("ok")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    (outcome,) = outcomes(h.bodies())
    assert isinstance(outcome, Outcome.Err)
    assert outcome.error.startswith("seconds is between 0 and 3600")
    await h.close()


@scenario
async def test_sleep_waits_and_says_so(tmp_path: Path) -> None:
    provider = FakeProvider([asks(call("sleep", seconds=0)), say("ok")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    assert outcomes(h.bodies()) == [Outcome.Ok("slept 0 s")]
    await h.close()


@scenario
async def test_a_job_cannot_cancel_itself(tmp_path: Path) -> None:
    source = "cancel('job:0:1')"
    provider = FakeProvider([script(source, background=True), say("started"), say("got it")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    said = users(h)
    assert len(said) == 2
    assert "a job ends itself by finishing: return from the script" in said[1]
    assert said[1].startswith("[job:0:1] code failed:")
    assert h.session.cursors() == [h.cursor]
    await h.close()


# a job's step ends other than done


@scenario
async def test_a_job_whose_cursor_is_aborted_is_reported_to_its_starter(tmp_path: Path) -> None:
    slow = FakeTool("slow", "never", gate=Gate())
    provider = FakeProvider([asks(call("slow", background=True)), say("started"), say("ok")])
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    (job,) = (c for c in h.session.cursors() if c != h.cursor)
    await h.abort(job)
    await h.settle()
    said = users(h)
    assert len(said) == 2, said
    assert said[1].startswith("[job:0:1] slow ")
    assert "interrupted" in said[1] or "aborted" in said[1]
    assert h.session.cursors() == [h.cursor]
    await h.close()


# a job's cursor, opened again after it is over, takes no message


@scenario
async def test_a_cancelled_job_reopened_takes_no_message(tmp_path: Path) -> None:
    slow = FakeTool("slow", "never", gate=Gate())
    provider = FakeProvider(
        [asks(call("slow", background=True)), asks(call("cancel", "c2", job="job:0:1")), say("ok")]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    assert h.session.cursors() == [h.cursor]
    job = await h.client.reopen(h.session.label("job:0:1"))
    await h.send("anyone?", cursor=job)
    await h.settle()
    assert (await h.view(job)).ending == Ending.Halted("job:0:1 is over: it takes no message")
    assert len(provider.requests) == 3, "no model was asked"
    assert users(h) == ["go"], "a job that is over reports nothing more"
    await h.close()


# a node of the extension's own kinds that is malformed

HOOKS_SAID = (
    'a code_hooks node\'s data is a JSON list of hook groups, each {"hooks": [names], "state": '
    'the id of a code_state node, "reach": [tool names]}'
)


@pytest.mark.parametrize(
    ("kind", "data", "said"),
    [
        ("job", "[]", "a job node's data is a JSON object"),
        ("job", '{"tool": "x"}', "a job node holds tool, args_raw, by and label"),
        (
            "code_hooks",
            '{"a": 1}',
            HOOKS_SAID,
        ),
        (
            "code_hooks",
            '["listen"]',
            HOOKS_SAID,
        ),
    ],
    ids=["job-not-object", "job-missing-keys", "hooks-not-list", "hooks-names-only"],
)
@scenario
async def test_a_malformed_node_of_the_extensions_kinds_fails_the_step_and_says_why(
    tmp_path: Path, kind: str, data: str, said: str
) -> None:
    provider = FakeProvider([asks(call("plant_node")), say("ok"), say("again")])
    h = await Harness.create(
        tmp_path, provider=provider, extensions=[Planter(kind, data), CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    if kind == "job":
        assert (await h.view(1)).ending == Ending.Failed(f"ValueError: {said}")
    else:
        assert (await h.view()).ending == Ending.Failed(f"ValueError: {said}")
    await h.close()


@scenario
async def test_a_job_whose_starter_is_closed_tells_the_session_instead(tmp_path: Path) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider([asks(call("slow", background=True)), say("started"), say("x")])
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    await h.client.close_cursor(h.cursor)
    let_go(slow)
    await h.settle()
    assert h.session.cursors() == []
    assert any(
        n.endswith("(cursor 0, which started it, is closed)") and "slow finished:\nslow done" in n
        for n in h.notices()
    ), h.notices()
    await h.close()


@scenario
async def test_a_background_script_that_defines_a_hook_but_never_installs_it_is_told(
    tmp_path: Path,
) -> None:
    source = "def on_message(messages):\n    return 'hi'\ndef other(x):\n    pass\n'ready'"
    provider = FakeProvider(
        [
            script(source, background=True),
            say("started"),
            say("oh"),
            script(source, "c2"),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    assert users(h)[1] == (
        "[job:0:1] code finished:\nready\n[note: on_message(messages) is defined, not installed, "
        "so this job is over: a bot calls pre_sample(on_message) before its script ends]"
    )
    assert h.session.cursors() == [h.cursor]
    await h.send("again")  # on a cursor that is no job, defining a function says nothing more
    await h.settle()
    assert outcomes(h.bodies())[-1] == Outcome.Ok("ready")
    await h.close()


@scenario
async def test_send_to_itself_names_the_jobs_labelled_with_its_number(tmp_path: Path) -> None:
    slow = FakeTool("slow", "never", gate=Gate())
    provider = FakeProvider(
        [
            asks(call("slow", background=True)),
            asks(call("send", "c2", text="hi", to=0)),
            asks(call("cancel", "c3", job="job:0:1")),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    assert outcomes(h.bodies())[1] == Outcome.Err(
        "cursor 0 is this cursor: say it in your reply (job:0:1 is cursor 1)"
    )
    await h.close()
