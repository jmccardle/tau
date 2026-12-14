"""Cancelling a background job (D36 section 3) while its step is in flight: `cancel` closes the
job's cursor before it marks the job over, so the `job_done` node is the last thing written for
the job and its last step reports nothing.

A bot's hook reply that an abort meets in `pre_reply` is committed with its call unanswered: core
commits a reply draft at an abort and runs no tools after one (the glossary's `Draft`), on any
cursor. That is core's rule, not the job's, so it is not asserted against here."""

import json
from pathlib import Path

from fakes import FakeProvider, FakeTool, Gate, Reply
from harness import Harness, say, scenario

from tau import Body, CodeMode, Cursor, Jobs, Node, Outcome, Part, Stop, Subject


def call(tool: str, id: str = "c1", **args: object) -> Part:
    return Part.Call(id, tool, json.dumps(args))


def asks(*calls: Part) -> Reply:
    return Reply(list(calls), Stop.Tools)


def script(source: str, id: str = "c1", **more: object) -> Reply:
    return asks(call("code", id, source=source, **more))


def outcomes(bodies: list[Body]) -> list[Outcome]:
    found = (b for b in bodies if isinstance(b, Body.Results))
    return [outcome for results in found for _, outcome, _ in results.outcomes]


def users(h: Harness) -> list[str]:
    return [b.text for b in h.bodies() if isinstance(b, Body.User)]


def custom(h: Harness, kind: str) -> list[Node]:
    return [n for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == kind]


def under(h: Harness, node: int) -> list[Node]:
    """Every node below `node`, at any depth."""
    tree = h.session.tree
    found: list[Node] = []
    todo = list(tree.children(node))
    while todo:
        child = tree.node(todo.pop())
        found.append(child)
        todo.extend(tree.children(child.id))
    return found


class HoldHookReply:
    """Holds the reply that runs a bot's hooks (a `code` call whose id starts `hook`) in
    `pre_reply` until the bot's cursor is aborted: the step is then in flight, past its sample, as
    a message that reached a bot just before a `cancel` leaves it."""

    name = "hold"

    def __init__(self) -> None:
        self.holding = Gate()  # released once a reply is held, so a test can wait for it

    async def pre_reply(self, cursor: Cursor, subject: Subject) -> str | None:
        draft = subject.draft
        if draft is None or not isinstance(draft.body, Body.Assistant):
            return None
        if any(isinstance(p, Part.Call) and p.id.startswith("hook") for p in draft.body.parts):
            self.holding.release()
            await cursor.aborted()
        return None


GREETER = """
def greet(messages):
    return "pong"

pre_sample(greet)
"""


@scenario
async def test_a_cancel_while_a_bots_hook_is_about_to_run_writes_nothing_after_job_done(
    tmp_path: Path,
) -> None:
    hold = HoldHookReply()
    provider = FakeProvider(
        [
            script(GREETER, background=True),
            say("started"),
            asks(call("cancel", "c2", job="job:0:1")),
            say("cancelled"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs(), hold])
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    await h.send("ping", cursor=bot)
    await hold.holding.wait()  # the bot's hook reply is drafted, not yet committed
    await h.send("stop it")
    await h.settle()
    assert outcomes(h.bodies())[-1] == Outcome.Ok("job:0:1 cancelled")
    assert h.session.cursors() == [h.cursor]
    (job,) = custom(h, "job")
    (done,) = custom(h, "job_done")
    assert done.body == Body.Custom("job_done", "[job:0:1] cancelled by cursor 0")
    later = [n.id for n in under(h, job.id) if n.id > done.id]
    assert later == [], "nothing is written for the job after it is marked done"
    assert users(h) == ["go", "stop it"], "a cancelled job sends nothing"
    await h.close()


@scenario
async def test_a_cancel_of_a_running_call_marks_it_done_once_and_sends_nothing(
    tmp_path: Path,
) -> None:
    slow = FakeTool("slow", "never", gate=Gate())
    provider = FakeProvider(
        [asks(call("slow", background=True)), asks(call("cancel", "c2", job="job:0:1")), say("ok")]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    (job,) = custom(h, "job")
    (done,) = custom(h, "job_done")
    assert done.body == Body.Custom("job_done", "[job:0:1] cancelled by cursor 0")
    (results,) = [n for n in under(h, job.id) if isinstance(n.body, Body.Results)]
    assert results.id < done.id, "the call's interrupted result is written before job_done"
    assert outcomes([results.body]) == [Outcome.Interrupted()]
    assert users(h) == ["go"]
    await h.close()


@scenario
async def test_two_cancels_of_one_job_in_a_batch_end_it_once(tmp_path: Path) -> None:
    slow = FakeTool("slow", "never", gate=Gate())
    provider = FakeProvider(
        [
            asks(call("slow", background=True)),
            asks(call("cancel", "c2", job="job:0:1"), call("cancel", "c3", job="job:0:1")),
            say("ok"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    said = outcomes(h.bodies())[1:]
    assert Outcome.Ok("job:0:1 cancelled") in said
    assert Outcome.Err("job:0:1 is being cancelled already") in said
    assert len(custom(h, "job_done")) == 1
    await h.close()


PARENT_JOB = """
code(source="while True:\\n    sleep(0.001)", background=True)
while True:
    sleep(0.001)
"""


@scenario
async def test_a_cancelled_job_leaves_the_jobs_it_started_running(tmp_path: Path) -> None:
    gate = Gate()
    provider = FakeProvider(
        [
            script(PARENT_JOB, background=True),
            Reply([call("cancel", "c2", job="job:0:1")], Stop.Tools, gate=gate),
            asks(call("jobs", "c3")),
            asks(call("cancel", "c4", job="job:0:2")),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.until(lambda: len(h.session.cursors()) == 3)  # the job, and the job it started
    gate.release()
    await h.settle()
    _, cancelled, listed, second = outcomes(h.bodies())
    assert cancelled == Outcome.Ok("job:0:1 cancelled")
    assert isinstance(listed, Outcome.Ok)
    assert listed.value.startswith("job:0:2  on cursor 2  running")
    assert second == Outcome.Ok("job:0:2 cancelled")
    assert h.session.cursors() == [h.cursor]
    await h.close()


# a message a job sent before it was cancelled


SENDS_THEN_WAITS = """
first()
send("sent before the cancel")
second()
send("never sent")
"""


@scenario
async def test_a_message_sent_before_a_cancel_is_delivered_and_starts_nothing_of_the_job(
    tmp_path: Path,
) -> None:
    """A job's `send` puts the message on the other cursor's scratchpad at once; `cancel` does not
    take it back, so it is read after the cancel (best effort, as `cancel` says). Reading it, and
    answering it, runs nothing of the job's: its cursor stays closed, its script is not run again,
    nothing more of it is written after its `job_done`, and a restart does not open it either."""
    first, second = FakeTool("first", "1", gate=Gate()), FakeTool("second", "2", gate=Gate())
    hold = FakeTool("hold", "held", gate=Gate())
    provider = FakeProvider(
        [
            script(SENDS_THEN_WAITS, background=True),
            asks(call("hold", "c2")),  # cursor 0 is busy when the message comes
            asks(call("cancel", "c3", job="job:0:1")),  # the other cursor cancels the job
            say("cancelled"),
            asks(call("send", "c4", text="are you there?", to=1)),  # cursor 0 answers the job
            say("read it"),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[first, second, hold], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    job = h.session.label("job:0:1")
    assert job == 1
    assert first.gate is not None
    first.gate.release()
    await h.until(lambda: len(second.calls) == 1)
    assert [i.data.text for i in h.session.cursor(h.cursor).items] == [  # pyright: ignore[reportAttributeAccessIssue]
        "[job:0:1] sent before the cancel"
    ], "queued on cursor 0, which is running hold"
    other = await h.client.open(h.session.tree.walk(h.session.cursor(h.cursor).at)[2].id)
    await h.send("cancel the job", cursor=other)
    await h.settle()
    assert job not in h.session.cursors()
    [done] = custom(h, "job_done")
    [job_node] = custom(h, "job")
    written = {n.id for n in under(h, job_node.id)}
    assert hold.gate is not None
    hold.gate.release()  # cursor 0 goes on, and reads the message
    assert second.gate is not None
    second.gate.release()
    await h.settle()
    assert "[job:0:1] sent before the cancel" in users(h), "delivered after the cancel"
    assert outcomes(h.bodies())[-1] == Outcome.Err(
        f"cursor 1 is not open (open: {', '.join(str(c) for c in h.session.cursors() if c)})"
    ), "the reply to the job finds it closed"
    assert job not in h.session.cursors()
    assert (len(first.calls), len(second.calls)) == (1, 1), "the script did not run again"
    assert custom(h, "job_done") == [done]
    assert {n.id for n in under(h, job_node.id)} == written, "nothing of the job is written after"
    assert not any("never sent" in u for u in users(h))
    await h.crash()
    await h.settle()
    assert job not in h.session.cursors(), "a restart does not open it"
    assert len(provider.requests) == 6
    await h.close()
