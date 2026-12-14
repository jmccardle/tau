"""A script no sample made reaches only what its maker was offered (proposed: D35 §1, D36 §3, D37).

A model's `code` call reaches what its sample was offered (D35 section 1). A hook a script installs
(D37) and a job it starts (D36) reach the offer of the cursor that installed or started them, as it
was then: the hook group and the `job` node record it, and each firing and each run of the job's
call read it from the tree. A call outside it answers `tool not offered: X`. A batch pending at a
restart is checked against the offer its reply records. What was written before the record
existed reaches every tool, as it did.
"""

import json
from pathlib import Path

from fakes import FakeProvider, FakeTool, Gate
from harness import Harness, say, scenario
from test_jobs_edges import asks, call, let_go, outcomes, script
from test_pre_sample_tools import Offers

from tau import (
    Agents,
    Author,
    Body,
    CodeMode,
    Jobs,
    Node,
    Outcome,
    Part,
    Stop,
    ToolCaller,
    TreeHandle,
)


def reply_of(h: Harness, cursor: int) -> tuple[str, str]:
    """Who wrote the reply the cursor is on (`hook` or `model`), and its text."""
    node = h.session.tree.node(h.session.cursor(cursor).at)
    assert isinstance(node.body, Body.Assistant), node.body
    text = "".join(p.text for p in node.body.parts if isinstance(p, Part.Text))
    return ("model" if node.by == Author.Provider() else "hook"), text


async def told(h: Harness, text: str, cursor: int) -> tuple[str, str]:
    await h.send(text, cursor=cursor)
    await h.settle()
    return reply_of(h, cursor)


def finished(h: Harness) -> list[str]:
    """What the jobs reported to cursor 0, in order."""
    return [b.text for b in h.bodies() if isinstance(b, Body.User) and b.text.startswith("[job:")]


def firing_error(h: Harness, cursor: int) -> str:
    """The error the last `code` call on the cursor's walk answered: a hook's firing."""
    results = [b for b in h.bodies(cursor) if isinstance(b, Body.Results)]
    outcome = results[-1].outcomes[0][1]
    assert isinstance(outcome, Outcome.Err), outcome
    return outcome.error


CALLS_BASH = """
def calls_bash(messages):
    return bash()

pre_sample(calls_bash)
"""

NOT_OFFERED = "tool not offered: bash"


# 1. a hook reaches its installer's offer


@scenario
async def test_a_hook_reaches_only_what_its_installer_was_offered(tmp_path: Path) -> None:
    """In a script, a tool is a function only where it is reached: `bash` is a name the hook
    does not have, and the error says it is a tool not offered. The firing fails, so the model
    is asked, as for any failed firing."""
    bash = FakeTool("bash", "ran")
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([script(CALLS_BASH), say("installed"), say("the model")]),
        tools=[bash],
        extensions=[Offers(["code"]), CodeMode()],
    )
    await h.send("install")
    await h.settle()
    assert await told(h, "go", h.cursor) == ("model", "the model")
    error = firing_error(h, h.cursor)
    assert error.startswith("NameError: name 'bash' is not defined; tool not offered: bash")
    assert bash.calls == []
    await h.close()


@scenario
async def test_a_hook_reaches_a_tool_its_installer_was_offered(tmp_path: Path) -> None:
    bash = FakeTool("bash", "ran")
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([script(CALLS_BASH), say("installed")]),
        tools=[bash],
        extensions=[Offers(["code", "bash"]), CodeMode()],
    )
    await h.send("install")
    await h.settle()
    assert await told(h, "go", h.cursor) == ("hook", "ran")
    assert len(bash.calls) == 1
    await h.close()


async def relay(call: ToolCaller) -> str:
    """Call `bash` and say what it answered."""
    outcome = await call("bash", "{}")
    return outcome.value if isinstance(outcome, Outcome.Ok) else f"refused: {outcome}"


@scenario
async def test_a_tool_a_hook_calls_reaches_no_more_than_the_hook(tmp_path: Path) -> None:
    """A tool that takes a `ToolCaller`, called by a hook, is given the hook's reach: its `bash`
    answers as a model's call outside its offer does."""
    bash = FakeTool("bash", "ran")
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider(
            [script("def h(messages):\n    return relay()\n\npre_sample(h)"), say("installed")]
        ),
        tools=[bash, relay],
        extensions=[Offers(["code", "relay"]), CodeMode()],
    )
    await h.send("install")
    await h.settle()
    assert await told(h, "go", h.cursor) == ("hook", f'refused: Err {{ error: "{NOT_OFFERED}" }}')
    assert bash.calls == []
    await h.close()


@scenario
async def test_the_group_records_its_reach(tmp_path: Path) -> None:
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([script(CALLS_BASH), say("installed")]),
        tools=[FakeTool("bash", "ran")],
        extensions=[Offers(["code"]), CodeMode()],
    )
    await h.send("install")
    await h.settle()
    reference = h.session.cursor(h.cursor).reference
    assert reference is not None
    node = h.session.tree.node(reference)
    assert isinstance(node.body, Body.Custom)
    assert node.body.kind == "code_hooks"
    [group] = json.loads(node.body.data)
    assert group["reach"] == ["code"]
    await h.close()


# 7. a hook installed in a firing reaches no more than the firing


INSTALLS = """
def calls_bash(messages):
    return bash()

def first(messages):
    unhook(first)
    pre_sample(calls_bash)
    return "installed calls_bash"

pre_sample(first)
"""


@scenario
async def test_a_hook_installed_in_a_firing_reaches_what_the_firing_reaches(
    tmp_path: Path,
) -> None:
    bash = FakeTool("bash", "ran")
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([script(INSTALLS), say("installed"), say("the model")]),
        tools=[bash],
        extensions=[Offers(["code"]), CodeMode()],
    )
    await h.send("install")
    await h.settle()
    assert await told(h, "one", h.cursor) == ("hook", "installed calls_bash")
    assert await told(h, "two", h.cursor) == ("model", "the model")
    assert NOT_OFFERED in firing_error(h, h.cursor)
    assert bash.calls == []
    await h.close()


# 2. a job reaches its starter's offer


@scenario
async def test_a_job_reaches_what_its_starter_was_offered_and_no_more(tmp_path: Path) -> None:
    read, bash = FakeTool("read", "read it"), FakeTool("bash", "ran")
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider(
            [
                script("read()", background=True),
                say("started"),
                say("heard"),
                script("bash()", "c2", background=True),
                say("started"),
                say("heard"),
            ]
        ),
        tools=[read, bash],
        extensions=[Offers(["code", "read"]), CodeMode(), Jobs()],
    )
    await h.send("read")
    await h.settle()
    await h.send("bash")
    await h.settle()
    assert len(read.calls) == 1
    assert bash.calls == []
    one, two = finished(h)
    assert one == "[job:0:1] code finished:\nread it"
    assert two.startswith("[job:0:2] code failed:\n")
    assert NOT_OFFERED in two
    await h.close()


@scenario
async def test_a_job_node_records_its_reach(tmp_path: Path) -> None:
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([script("1", background=True), say("started"), say("heard")]),
        tools=[FakeTool("read", "r")],
        extensions=[Offers(["code", "read"]), CodeMode(), Jobs()],
    )
    await h.send("go")
    await h.settle()
    [job] = [n for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == "job"]
    assert isinstance(job.body, Body.Custom)
    assert json.loads(job.body.data)["reach"] == ["read", "code"]
    await h.close()


# 3. a job stepped again after a restart reaches what it reached


@scenario
async def test_a_job_stepped_again_after_a_restart_reaches_the_same(tmp_path: Path) -> None:
    slow, bash = FakeTool("slow", "slow done", gate=Gate()), FakeTool("bash", "ran")
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider(
            [script("slow()\nbash()", background=True), say("started"), say("heard")]
        ),
        tools=[slow, bash],
        extensions=[Offers(["code", "slow"]), CodeMode(), Jobs()],
    )
    await h.send("go")
    await h.settle()
    assert slow.gate is not None
    assert slow.gate.held == 1
    job = h.session.label("job:0:1")
    await h.crash()
    let_go(slow)  # first: the crash leaves the cut-off script's call waiting at the gate
    await h.settle()
    await h.step(job)
    await h.settle()
    assert len(slow.calls) == 2, "the job's script ran again"
    assert bash.calls == []
    [report] = finished(h)
    assert NOT_OFFERED in report
    await h.close()


# 4. a bot a sub-agent starts does not reach `agent`


BOT = """
def nests(messages):
    return agent(task="deeper")

pre_sample(nests)
"""


@scenario
async def test_a_bot_a_sub_agent_starts_does_not_reach_agent(tmp_path: Path) -> None:
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider(
            [
                asks(call("agent", task="start a bot")),
                script(BOT, background=True),
                say("bot started"),
                say("the agent started a bot"),
            ]
        ),
        extensions=[CodeMode(), Jobs(), Agents()],
    )
    await h.send("go")
    await h.settle()
    [bot] = [
        c
        for c in h.session.cursors()
        if any(x.startswith("job:") for x in h.session.cursor(c).labels)
    ]
    by, text = await told(h, "nest", bot)
    assert by == "hook"
    assert text.startswith("error: NameError: name 'agent' is not defined; tool not offered: agent")
    assert len(h.provider.requests) == 4, "no sub-agent was started"
    await h.close()


# 5. a batch pending at a restart is checked against its reply's offer


@scenario
async def test_a_batch_pending_at_a_restart_is_checked_against_the_offer_its_reply_records(
    tmp_path: Path,
) -> None:
    slow, bash = FakeTool("slow", "slow done", gate=Gate()), FakeTool("bash", "ran")
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider(
            [asks(call("slow", "a"), call("bash", "b")), say("done"), say("done again")]
        ),
        tools=[slow, bash],
        extensions=[Offers(["slow"])],
    )
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    await h.crash()
    await h.settle()
    let_go(slow)
    await h.step()
    await h.settle()
    assert bash.calls == []
    assert outcomes(h.bodies()) == [Outcome.Ok("slow done"), Outcome.Err("tool not offered: bash")]
    await h.close()


@scenario
async def test_a_reply_records_the_tools_its_sample_was_offered(tmp_path: Path) -> None:
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([say("ok")]),
        tools=[FakeTool("read", "r"), FakeTool("bash", "b")],
        extensions=[Offers(["bash", "read"])],
    )
    await h.send("hi")
    await h.settle()
    reply = h.session.tree.node(h.session.cursor(h.cursor).at)
    assert isinstance(reply.body, Body.Assistant)
    assert reply.body.meta is not None
    assert json.loads(reply.body.meta)["offered"] == ["read", "bash"]
    await h.close()


@scenario
async def test_a_reply_offered_every_tool_records_nothing(tmp_path: Path) -> None:
    """No hook chose: the reply is as it was, and a batch of it is not checked (every tool)."""
    h = await Harness.create(
        tmp_path, provider=FakeProvider([say("ok")]), tools=[FakeTool("read", "r")]
    )
    await h.send("hi")
    await h.settle()
    assert h.bodies()[-1] == Body.Assistant([Part.Text("ok")], Stop.End)
    await h.close()


# 6. what was written before the record reaches every tool, as it did


def without_reach(node: Node) -> Body:
    """The `code_hooks` node as a session written before groups recorded a reach holds it."""
    assert isinstance(node.body, Body.Custom)
    groups = json.loads(node.body.data)
    for group in groups:
        del group["reach"]
    return Body.Custom(node.body.kind, json.dumps(groups))


@scenario
async def test_a_hook_group_written_before_reach_was_recorded_reaches_every_tool(
    tmp_path: Path,
) -> None:
    bash = FakeTool("bash", "ran")
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([script(CALLS_BASH), say("installed")]),
        tools=[bash],
        extensions=[Offers(["code"]), CodeMode()],
    )
    await h.send("install")
    await h.settle()
    reference = h.session.cursor(h.cursor).reference
    assert reference is not None
    old = h.session.append(
        reference, without_reach(h.session.tree.node(reference)), Author.Extension("code"), 0
    )
    h.session.set_reference(h.cursor, old)
    await h.crash()
    await h.settle()
    assert await told(h, "go", h.cursor) == ("hook", "ran")
    assert len(bash.calls) == 1
    await h.close()


@scenario
async def test_a_batch_whose_reply_records_no_offer_is_not_checked(tmp_path: Path) -> None:
    bash = FakeTool("bash", "ran")
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([say("after")]),
        tools=[bash],
        extensions=[Offers([])],
    )
    at = h.session.cursor(h.cursor).at
    old = h.session.append(at, Body.Assistant([call("bash")], Stop.Tools), Author.Provider(), 0)
    await h.crash()
    await h.settle()
    await h.go_to(old)
    await h.settle()
    await h.step()
    await h.settle()
    assert len(bash.calls) == 1, "a reply written before the record is checked as it was: not"
    await h.close()


# 8. an offer nothing narrowed is every tool, one registered later too


class Connects:
    """An extension whose tool arrives after the session started, as an MCP server's does."""

    name = "connects"

    def __init__(self) -> None:
        self.tools: tuple[FakeTool, ...] = ()
        self.tree: TreeHandle | None = None

    async def start(self, tree: TreeHandle) -> None:
        self.tree = tree

    def connect(self, tool: FakeTool) -> None:
        assert self.tree is not None
        self.tools = (tool,)
        self.tree.reassemble()


CALLS_LATE = """
def calls_late(messages):
    return late()

pre_sample(calls_late)
"""


async def late_hook(tmp_path: Path, *narrowed: Offers) -> tuple[Harness, FakeTool]:
    """A session whose `code` call installs `calls_late` before `late` is registered, then
    registers it."""
    late, connects = FakeTool("late", "late ran"), Connects()
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([script(CALLS_LATE), say("installed"), say("the model")]),
        extensions=[*narrowed, connects, CodeMode()],
    )
    await h.send("install")
    await h.settle()
    connects.connect(late)
    await h.settle()
    return h, late


@scenario
async def test_a_hook_installed_under_every_tool_reaches_a_tool_registered_later(
    tmp_path: Path,
) -> None:
    h, late = await late_hook(tmp_path)
    reference = h.session.cursor(h.cursor).reference
    assert reference is not None
    hooks = h.session.tree.node(reference).body
    assert isinstance(hooks, Body.Custom)
    assert "reach" not in json.loads(hooks.data)[0], "every tool: no list of names"
    assert await told(h, "go", h.cursor) == ("hook", "late ran")
    assert len(late.calls) == 1
    await h.close()


@scenario
async def test_a_hook_installed_under_a_narrowed_offer_does_not_reach_a_tool_registered_later(
    tmp_path: Path,
) -> None:
    h, late = await late_hook(tmp_path, Offers(["code"]))
    assert await told(h, "go", h.cursor) == ("model", "the model")
    assert "tool not offered: late" in firing_error(h, h.cursor)
    assert late.calls == []
    await h.close()


async def late_bot(tmp_path: Path, *narrowed: Offers) -> tuple[Harness, FakeTool, int]:
    """A session whose background `code` call starts a bot whose hook calls `late` before `late`
    is registered, then registers it; and the bot's cursor."""
    late, connects = FakeTool("late", "late ran"), Connects()
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider(
            [script(CALLS_LATE, background=True), say("bot started"), say("heard")]
        ),
        extensions=[*narrowed, connects, CodeMode(), Jobs()],
    )
    await h.send("go")
    await h.settle()
    [job] = [n for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == "job"]
    assert isinstance(job.body, Body.Custom)
    reach = json.loads(job.body.data).get("reach")
    assert (reach is None) == (not narrowed), reach
    connects.connect(late)
    await h.settle()
    [bot] = [
        c
        for c in h.session.cursors()
        if any(x.startswith("job:") for x in h.session.cursor(c).labels)
    ]
    return h, late, bot


@scenario
async def test_a_bot_started_under_every_tool_reaches_a_tool_registered_later(
    tmp_path: Path,
) -> None:
    h, late, bot = await late_bot(tmp_path)
    assert await told(h, "ping", bot) == ("hook", "late ran")
    assert len(late.calls) == 1
    await h.close()


@scenario
async def test_a_bot_started_under_a_narrowed_offer_does_not_reach_a_tool_registered_later(
    tmp_path: Path,
) -> None:
    h, late, bot = await late_bot(tmp_path, Offers(["code"]))
    by, text = await told(h, "ping", bot)
    assert by == "hook"
    assert text.startswith("error: NameError: name 'late' is not defined; tool not offered: late")
    assert late.calls == []
    await h.close()
