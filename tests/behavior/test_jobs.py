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
    Prune,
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
    """The bodies of the line of nodes under `node` (a job's walk, after its `job` node): not
    the definitions that hang beside it (its reference walk's unset `Config`, `Custom` nodes)."""
    line: list[Body] = []
    tree = h.session.tree
    walked = [c for c in tree.children(node) if not _custom(tree.node(c).body)]
    while walked:
        made = tree.node(walked[0])
        line.append(made.body)
        walked = [c for c in tree.children(made.id) if not _custom(tree.node(c).body)]
    return line


def _custom(body: Body) -> bool:
    return isinstance(body, Body.Custom | Body.Config)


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
        "state": None,
    }, "no script has left a state: its line's scripts start empty"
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
    assert listed == Outcome.Ok("job:0:1  on cursor 1  running  reports to cursor 0  slow: {}")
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
            "this cursor has no parent to send to (no job or agent started it): say it in "
            "your reply, or name a cursor with to (open: none)"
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
async def test_what_a_job_starts_reports_past_it_to_the_cursor_that_can_read(
    tmp_path: Path,
) -> None:
    provider = FakeProvider(
        [
            script('shout("a", background=True).split()[0]', background=True),
            say("started"),
            say("one"),
            say("two"),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[shout], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    assert sorted(users(h)[1:]) == [
        "[job:0:1] code finished:\njob:0:2",
        "[job:0:2] shout finished:\nA",
    ]
    await h.close()


@scenario
async def test_an_agent_a_job_starts_is_labelled_for_the_cursor_that_can_read(
    tmp_path: Path,
) -> None:
    provider = FakeProvider([asks(call("agent", task="look", background=True)), *[say("ok")] * 3])
    h = await Harness.create(tmp_path, provider=provider, extensions=[Agents(), Jobs()])
    await h.send("go")
    await h.settle()
    assert [label for label, _ in h.session.labels()] == ["agent:0:1", "job:0:1"]
    await h.close()


JOIN = """
job_can_read = True
started = shout("a", background=True).split()[0]
got = []
while not got:
    got = receive()
    sleep(0.001)
started, got[0]["sender"], got[0]["text"], receive()
"""


@scenario
async def test_a_script_that_reads_receives_the_results_of_the_jobs_it_starts(
    tmp_path: Path,
) -> None:
    provider = FakeProvider([script(JOIN, background=True), say("started"), say("ok")])
    h = await Harness.create(
        tmp_path, provider=provider, tools=[shout], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    assert users(h)[1:] == [
        "[job:0:1] code finished:\n('job:1:1', 'job:1:1', 'shout finished:\\nA', [])"
    ]
    assert len(provider.requests) == 3
    await h.close()


UNREAD = """
job_can_read = True
inner = shout("a", background=True).split()[0]
while inner in jobs():
    sleep(0.001)
"never looked"
"""


@scenario
async def test_what_a_job_never_received_goes_to_its_parent_when_it_ends(tmp_path: Path) -> None:
    provider = FakeProvider([script(UNREAD, background=True), say("started"), say("ok")])
    h = await Harness.create(
        tmp_path, provider=provider, tools=[shout], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    assert users(h)[1:] == [
        "[job:1:1] shout finished:\nA",
        "[job:0:1] code finished:\nnever looked",
    ]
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


SECRETARY = """
def triage(messages):
    for m in messages:
        if m["sender"] in waiting and "finished" in m["text"]:
            waiting.remove(m["sender"])
            assert m["text"].startswith("shout finished:")
            reports.append(m["text"].split("\\n", 1)[1])
    if not waiting:
        unhook(triage)
        return "all: " + ", ".join(sorted(reports))

pre_sample(triage)
reports = []
waiting = [shout(t, background=True).split()[0] for t in ("a", "b")]
"""


@scenario
async def test_a_bot_starts_jobs_gathers_their_results_and_reports_once(tmp_path: Path) -> None:
    provider = FakeProvider([script(SECRETARY, background=True), say("started"), say("got it")])
    h = await Harness.create(
        tmp_path, provider=provider, tools=[shout], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    assert users(h) == ["go", "[job:0:1] code finished:\nall: A, B"]
    assert len(provider.requests) == 3, "the bot and its jobs asked no model"
    assert h.session.cursors() == [0], "the bot and its jobs are closed"
    await h.close()


LISTENER = """
def listen(messages):
    said = [m["text"] for m in messages]
    heard.extend(text for text in said if "stop" not in text)
    if any("stop" in text for text in said):
        unhook(listen)
        return "stopped after " + str(len(heard))

heard = []
pre_sample(listen)
"""


@scenario
async def test_a_bot_waits_for_messages_and_ends_when_its_last_hook_is_removed(
    tmp_path: Path,
) -> None:
    provider = FakeProvider(
        [
            script(LISTENER, background=True),
            asks(call("jobs", "c2")),
            asks(call("send", "c3", text="one", to=1), call("send", "c4", text="stop", to=1)),
            say("sent"),
            say("ok"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    listed = outcomes(h.bodies())[1]
    assert isinstance(listed, Outcome.Ok)
    assert (
        "job:0:1  on cursor 1  waiting for messages (listen)" in listed.value
        or "running" in listed.value
    )
    assert users(h)[-1] == "[job:0:1] code finished:\nstopped after 1"
    await h.close()


GREETER = """
def greet(messages):
    if "ping" in messages[-1]["text"]:
        return "pong"

pre_sample(greet)
"""


@scenario
async def test_a_hook_on_a_cursor_with_a_model_answers_or_lets_the_model(tmp_path: Path) -> None:
    provider = FakeProvider([script(GREETER), say("installed"), say("hello to you")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    await h.send("ping")
    await h.settle()
    assert len(provider.requests) == 2, "the hook answered: no model was asked"
    await h.send("hello")
    await h.settle()
    assert replies(h) == ["installed", "pong", "hello to you"]
    assert len(provider.requests) == 3
    await h.close()


@scenario
async def test_only_a_function_a_script_defined_is_a_hook(tmp_path: Path) -> None:
    lines = ["def f(messages):", "    pass", "try:", "    unhook(f)"]
    lines += ["except ValueError as e:", "    print(e)", "pre_sample(len)"]
    source = "\n".join(lines)
    provider = FakeProvider([script(source), say("done")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    assert outcomes(h.bodies()) == [
        Outcome.Err(
            "f is not a hook (installed: none)\nTypeError: a hook is a function this script or "
            "an earlier one defined with def, at the top level (line 7: pre_sample(len))"
        )
    ]
    await h.close()


@scenario
async def test_a_closure_or_a_lambda_is_refused_as_a_hook_when_it_is_installed(
    tmp_path: Path,
) -> None:
    closure = "\n".join(
        [
            "def make():",
            "    def hook(messages):",
            "        pass",
            "    return hook",
            "pre_sample(make())",
        ]
    )
    lam = "pre_sample(lambda messages: None)"
    provider = FakeProvider([script(closure), script(lam, "c2"), say("done")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    fix = "which is not kept: write def name(messages): at the top level, reading the script's "
    assert outcomes(h.bodies()) == [
        Outcome.Err(
            f"TypeError: a hook is a top-level def, not hook, defined inside make, {fix}"
            "variables (line 5: pre_sample(make()))"
        ),
        Outcome.Err(
            f"TypeError: a hook is a top-level def, not a lambda, {fix}variables "
            "(line 1: pre_sample(lambda messages: None))"
        ),
    ]
    await h.close()


@scenario
async def test_a_bot_whose_own_script_fails_is_over_and_says_so(tmp_path: Path) -> None:
    source = "def f(messages):\n    pass\npre_sample(f)\nprint('up', flush=True)\n1 / 0"
    provider = FakeProvider([script(source, background=True), say("started"), say("oh")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    assert (
        users(h)[1]
        == "[job:0:1] code failed:\nup\nZeroDivisionError: division by zero (line 5: 1 / 0)"
    )
    assert h.session.cursors() == [h.cursor]
    await h.close()


FRAGILE = """
def fragile(messages):
    if "boom" in messages[-1]["text"]:
        raise ValueError("no")
    unhook(fragile)
    return "bye"

pre_sample(fragile)
"""


@scenario
async def test_a_hook_that_fails_tells_the_starter_and_the_bot_stays(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            script(FRAGILE, background=True),
            asks(call("send", "c2", text="boom", to=1)),
            say("sent"),
            asks(call("send", "c3", text="fine", to=1)),
            say("sent again"),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    said = users(h)
    assert said[1].startswith("[job:0:1] a hook failed; the bot is still running:\nValueError: no")
    assert said[-1] == "[job:0:1] code finished:\nbye"
    await h.close()


@scenario
async def test_a_script_that_returns_is_told_how_a_script_ends(tmp_path: Path) -> None:
    provider = FakeProvider([script("return 1"), say("done")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()])
    await h.send("go")
    await h.settle()
    assert outcomes(h.bodies()) == [
        Outcome.Err(
            "SyntaxError: 'return' outside function: a script is not a function; end it with "
            "the value as its last line (line 1)"
        )
    ]
    await h.close()


TIMER = """
def tick(messages):
    seen.extend(m["text"].split(":")[0] for m in messages if m["sender"] == timer)
    if "code finished" in seen:
        unhook(tick)
        return ", ".join(seen)

seen = []
pre_sample(tick)
timer = code(source="sleep(0.001)\\nsend('wake')", background=True).split()[0]
"""


@scenario
async def test_a_bot_starts_a_script_in_the_background_as_its_timer(tmp_path: Path) -> None:
    provider = FakeProvider([script(TIMER, background=True), say("started"), say("ok")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    assert users(h)[1:] == ["[job:0:1] code finished:\nwake, code finished"]
    await h.close()


HEARS = """
got = []
while not got:
    got = receive()
    sleep(0.001)
got[0]["text"], got[0]["sender"]
"""


@scenario
async def test_receive_gives_what_reached_a_job_before_it_began(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            asks(
                call("code", "c1", source=HEARS, background=True),
                call("send", "c2", text="early", to=1),
            ),
            say("started"),
            say("ok"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    assert users(h)[1:] == ["[job:0:1] code finished:\n('early', 'cursor 0')"]
    await h.close()


@scenario
async def test_a_hook_is_kept_on_a_pruned_line(tmp_path: Path) -> None:
    work = FakeTool("work", "worked " * 50)
    provider = FakeProvider(
        [
            asks(call("code", "c1", source=GREETER), call("work", "w")),
            say("Done one."),
            say("Done two."),
            say("Done three."),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[work], extensions=[CodeMode(), Jobs(), Prune()]
    )
    for text in ("task one", "task two", "task three"):
        await h.send(text)
        await h.settle()
    before = {n.id for n in h.session.tree.walk(h.session.cursor(h.cursor).at)}
    await h.run("prune")
    await h.settle()
    after = {n.id for n in h.session.tree.walk(h.session.cursor(h.cursor).at)}
    assert not before <= after, "the cursor is on a new line"
    await h.send("ping")
    await h.settle()
    assert replies(h)[-1] == "pong"
    assert len(provider.requests) == 4, "the hook answered on the new line: no model was asked"
    await h.close()
