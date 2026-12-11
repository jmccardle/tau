"""Where a job hangs (D36 section 3, proposed): beside the reply that asked for it, so its line is
the conversation that led to it, with the model in force there, including in a session that
started with no model and had one set by `/model` (D39 section 4)."""

from pathlib import Path

import pytest
from fakes import FAKE_MODEL, FakeProvider, FakeTool, Gate
from harness import Harness, say, scenario
from test_jobs_edges import asks, call, let_go, script, users

from tau import Author, Body, CodeMode, Ending, Jobs, Node, Part

NONE_BOT = """
def listen(messages):
    return None

pre_sample(listen)
"""


@scenario
async def test_a_cursor_on_a_jobs_line_is_answered_when_the_session_started_with_no_model(
    tmp_path: Path,
) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider(
        [asks(call("slow", background=True)), say("started"), say("a model's answer"), say("read")]
    )
    h = await Harness.create(
        tmp_path, unconfigured=True, provider=provider, tools=[slow], extensions=[Jobs()]
    )
    await h.run("model", {"model": FAKE_MODEL})
    await h.send("go")
    await h.settle()
    job = h.session.label("job:0:1")
    asked = h.session.tree.walk(h.session.cursor(job).at)[-2].id
    other = await h.client.open(asked)
    await h.send("what is this line?", cursor=other)
    await h.settle()
    assert (await h.view(other)).ending == Ending.Done()
    node = h.session.tree.node(h.session.cursor(other).at)
    assert node.by == Author.Provider()
    let_go(slow)
    await h.settle()
    await h.close()


@scenario
async def test_a_bot_whose_hook_returns_none_works_when_the_session_started_with_no_model(
    tmp_path: Path,
) -> None:
    provider = FakeProvider([script(NONE_BOT, background=True), say("started"), say("model said")])
    h = await Harness.create(
        tmp_path, unconfigured=True, provider=provider, extensions=[CodeMode(), Jobs()]
    )
    await h.run("model", {"model": FAKE_MODEL})
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    await h.send("ping", cursor=bot)
    await h.settle()
    assert (await h.view(bot)).ending == Ending.Done()
    node = h.session.tree.node(h.session.cursor(bot).at)
    assert (await h.view(bot)).model == FAKE_MODEL
    node = h.session.tree.node(h.session.cursor(bot).at)
    assert node.by == Author.Extension("jobs"), "the hook let it pass: the job reports its call"
    assert isinstance(node.body, Body.Assistant)
    assert [p.text for p in node.body.parts if isinstance(p, Part.Text)] == [
        "(the script printed nothing and its last line has no value)"
    ]
    await h.close()


def nodes_of(h: Harness, kind: str) -> list[Node]:
    return [n for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == kind]


def reply_with_call(h: Harness, text: str) -> Node:
    """The `Assistant` node that made a call whose arguments contain `text`."""
    return next(
        n
        for n in h.nodes()
        if isinstance(n.body, Body.Assistant)
        and any(isinstance(p, Part.Call) and text in p.args_raw for p in n.body.parts)
    )


@scenario
async def test_a_job_hangs_beside_the_reply_that_asked_for_it_and_its_line_has_the_conversation(
    tmp_path: Path,
) -> None:
    """D36 section 3: the `job` node is under the parent of the reply that made the call (the
    prompting message), `derived_from` the reply; a cursor asked on the job's line is sent the
    conversation that led to it."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider(
        [asks(call("slow", background=True)), say("started"), say("answer"), say("read")]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    (job,) = nodes_of(h, "job")
    reply = reply_with_call(h, "background")
    prompt = next(n for n in h.nodes() if isinstance(n.body, Body.User) and n.body.text == "go")
    assert reply.parent == prompt.id
    assert job.parent == prompt.id, "beside the reply, not under the prefix"
    assert job.derived_from == reply.id
    first = h.session.tree.children(job.id)
    walk = h.session.tree.walk(h.session.cursor(h.session.label("job:0:1")).at)
    other = await h.client.open(walk[-1].id)
    await h.send("what happened?", cursor=other)
    await h.settle()
    assert prompt.id in h.provider.requests[-1].walk, "the model is sent what led to the job"
    assert first, "the job's unset Config and message hang under the job node"
    let_go(slow)
    await h.settle()
    await h.close()


STARTER = "def twice(x):\n    return x * 2\n\nbase = 20"
USES = "print(twice(base) + 2)"


@scenario
async def test_a_job_uses_what_an_earlier_script_defined_before_and_within_the_batch(
    tmp_path: Path,
) -> None:
    """The starter's state (the batch's own first call, then earlier turns) is read before the
    state the job's line carries, which is the same conversation above the prompting message."""
    provider = FakeProvider(
        [
            script(STARTER),
            say("defined"),
            script("base = 40", "c2"),
            say("changed"),
            script(USES, "c3", background=True),
            say("started"),
            say("read"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    for text in ("one", "two", "three"):
        await h.send(text)
        await h.settle()
    assert "[job:0:1] code finished:\n82" in users(h)
    await h.close()


@scenario
async def test_a_job_started_by_a_job_hangs_beside_the_reply_that_asked(tmp_path: Path) -> None:
    inner = "print('inner')"
    outer = f"code({inner!r}, background=True)\nprint('outer')"
    provider = FakeProvider([script(outer, background=True), say("started"), say("read")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    jobs = nodes_of(h, "job")
    assert len(jobs) == 2
    outer_job, inner_job = jobs
    parent = h.session.tree.node(inner_job.parent or 0)
    assert isinstance(parent.body, Body.User), "under the message that began the outer job's line"
    assert parent.parent == outer_job.id
    await h.close()


@scenario
async def test_a_job_started_in_the_batch_of_the_script_that_defined_what_it_uses(
    tmp_path: Path,
) -> None:
    if Harness.eager:
        pytest.skip("a batch's calls start together on an eager loop: the job may run first")
    provider = FakeProvider(
        [
            asks(
                call("code", "c1", source=STARTER), call("code", "c2", source=USES, background=True)
            ),
            say("started"),
            say("read"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    assert "[job:0:1] code finished:\n42" in users(h)
    await h.close()


@scenario
async def test_what_the_starters_batch_left_wins_over_an_older_state_on_the_jobs_line(
    tmp_path: Path,
) -> None:
    if Harness.eager:
        pytest.skip("a batch's calls start together on an eager loop: the job may run first")
    provider = FakeProvider(
        [
            script(STARTER),
            say("defined"),
            asks(
                call("code", "c2", source="base = 40"),
                call("code", "c3", source=USES, background=True),
            ),
            say("started"),
            say("read"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    for text in ("one", "two"):
        await h.send(text)
        await h.settle()
    assert "[job:0:1] code finished:\n82" in users(h)
    await h.close()


STARTING_BOT = """
def listen(messages):
    if messages[-1]["text"] == "ping":
        code("print('from the hook')", background=True)
    return "started"

pre_sample(listen)
"""


@scenario
async def test_a_job_a_hook_starts_hangs_beside_the_hooks_drafted_call(tmp_path: Path) -> None:
    provider = FakeProvider([script(STARTING_BOT, background=True), say("started"), say("read")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    await h.send("ping", cursor=bot)
    await h.settle()
    jobs = nodes_of(h, "job")
    assert len(jobs) == 2
    ping = next(n for n in h.nodes() if isinstance(n.body, Body.User) and n.body.text == "ping")
    assert jobs[1].parent == ping.id, "beside the hook's drafted call, under the message it answers"
    drafted = next(
        n
        for n in h.nodes()
        if n.by == Author.Extension("code")
        and isinstance(n.body, Body.Assistant)
        and n.parent == ping.id
    )
    assert jobs[1].derived_from == drafted.id
    await h.close()
