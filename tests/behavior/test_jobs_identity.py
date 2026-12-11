"""Which cursor is a job (D36 sections 2 and 3, proposed): the one that carries the job's label.

The `job` node on a walk records what the job runs and why the line exists; it makes no cursor a
job. So a cursor without the label is an ordinary cursor wherever it is, a job's line included,
and the job's cursor moved off its line has nothing to run. Each test here is one case of that;
two of them pin what core and `CodeMode` do today, where the question is still open."""

from pathlib import Path

from fakes import FakeProvider, FakeTool, Gate
from harness import Harness, say, scenario
from test_jobs_edges import asks, call, let_go, outcomes, script, users

from tau import Author, Body, CodeMode, Ending, Jobs, Outcome, Part


def job_dones(h: Harness) -> list[str]:
    return [
        n.body.data
        for n in h.nodes()
        if isinstance(n.body, Body.Custom) and n.body.kind == "job_done"
    ]


def listed(h: Harness, cursor: int | None = None) -> list[str]:
    """What each `jobs()` call on the cursor answered."""
    return [
        o.value
        for o in outcomes(h.bodies(cursor))
        if isinstance(o, Outcome.Ok) and ("reports to" in o.value or "no background" in o.value)
    ]


def said(h: Harness, cursor: int | None) -> str:
    """The text of the reply the cursor is on, and that a provider (a model) wrote it."""
    node = h.session.tree.node(h.session.cursor(h.cursor if cursor is None else cursor).at)
    assert node.by == Author.Provider(), node.by
    assert isinstance(node.body, Body.Assistant)
    return "".join(p.text for p in node.body.parts if isinstance(p, Part.Text))


BOT = """
def listen(messages):
    send("heard " + messages[-1]["text"])
    return "ack"

pre_sample(listen)
"""


# a cursor without the label, on a job's line


@scenario
async def test_the_users_cursor_on_a_running_jobs_line_is_answered_by_the_model(
    tmp_path: Path,
) -> None:
    """Case 1. The user's own cursor, moved onto the line of a job that is still running, is
    not the job: its message is answered by the model, and the job goes on and reports once."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider(
        [asks(call("slow", background=True)), say("started"), say("a model's answer"), say("read")]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    job = h.session.label("job:0:1")
    asked = h.session.tree.walk(h.session.cursor(job).at)[-2].id  # the message that began it
    await h.go_to(asked)
    await h.send("what is this line?")
    await h.settle()
    assert (await h.view()).ending == Ending.Done()
    assert said(h, None) == "a model's answer"
    assert h.session.cursor(job).busy, "the job is still running its call"
    assert len(slow.calls) == 1
    assert job_dones(h) == []
    let_go(slow)
    await h.settle()
    assert len(slow.calls) == 1
    assert job_dones(h) == ["[job:0:1] slow finished:\nslow done"]
    assert users(h)[-1] == "[job:0:1] slow finished:\nslow done", "it reports to cursor 0, there"
    await h.close()


@scenario
async def test_a_cursor_on_a_finished_jobs_line_is_answered_by_the_model(tmp_path: Path) -> None:
    """Case 2. The same once the job is over: the line is history like any other."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider(
        [asks(call("slow", background=True)), say("started"), say("read"), say("a model's answer")]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    job = h.session.label("job:0:1")
    let_go(slow)
    await h.settle()
    assert job not in h.session.cursors()
    tip = h.session.closed()[0][1]
    cursor = await h.client.open(tip)
    await h.send("continue from here", cursor=cursor)
    await h.settle()
    assert (await h.view(cursor)).ending == Ending.Done()
    assert said(h, cursor) == "a model's answer"
    assert len(slow.calls) == 1
    assert len(job_dones(h)) == 1
    await h.close()


@scenario
async def test_a_bare_step_on_an_unanswered_batch_runs_it_again_on_any_cursor(
    tmp_path: Path,
) -> None:
    """Case 5. Pins core, not `Jobs` (which is not loaded): a cursor opened on a batch another
    cursor is still running stands at "run the tools", and a bare step runs them, a second time,
    onto a branch of its own. A message there is answered by the model instead."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider([asks(call("slow")), say("after"), say("after, on the branch")])
    h = await Harness.create(tmp_path, provider=provider, tools=[slow])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    branch = await h.client.open(h.session.cursor(h.cursor).at)
    await h.settle()
    assert len(slow.calls) == 1, "opening a cursor runs nothing"
    await h.step(branch)
    await h.until(lambda: len(slow.calls) == 2)
    let_go(slow)
    await h.settle()
    assert outcomes(h.bodies(branch)) == [Outcome.Ok("slow done")]
    assert h.session.cursor(branch).at != h.session.cursor(h.cursor).at
    await h.close()


@scenario
async def test_a_bare_step_on_a_jobs_unanswered_batch_runs_the_call_but_ends_nothing(
    tmp_path: Path,
) -> None:
    """Case 5, on a job's line. Core runs the call again for the unlabelled cursor, as it does
    on any line; `Jobs` takes no part, so that run writes no `job_done` and reports nothing.
    The job's own result is still delivered, once."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider(
        [asks(call("slow", background=True)), say("started"), say("read"), say("on the branch")]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    job = h.session.label("job:0:1")
    branch = await h.client.open(h.session.cursor(job).at)
    await h.settle()
    assert len(slow.calls) == 1
    await h.step(branch)
    await h.until(lambda: len(slow.calls) == 2)
    assert job_dones(h) == []
    let_go(slow)
    await h.settle()
    assert job_dones(h) == ["[job:0:1] slow finished:\nslow done"]
    assert users(h).count("[job:0:1] slow finished:\nslow done") == 1
    assert branch in h.session.cursors(), "the other cursor is not closed as a job is"
    assert outcomes(h.bodies(branch)) == [Outcome.Ok("slow done")]
    await h.close()


# the job's cursor, off its line


@scenario
async def test_a_jobs_cursor_moved_off_its_line_runs_nothing_and_is_still_listed_and_cancelled(
    tmp_path: Path,
) -> None:
    """Cases 3 and 9. A job cut off by a restart is at rest. Moved to another line, its cursor
    has nothing to run: a message there is answered by the model, nothing is reported and no
    `job_done` is written. `jobs()` and `cancel()` go by the label, so it is still listed and can
    still be ended."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider(
        [
            asks(call("slow", background=True)),
            say("started"),
            say("a model's answer"),
            asks(call("jobs", "c2")),
            asks(call("cancel", "c3", job="job:0:1")),
            say("ok"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    await h.crash()
    await h.settle()
    job = h.session.label("job:0:1")
    await h.go_to(h.session.cursor(h.cursor).at, cursor=job)
    await h.send("you are on another line now", cursor=job)
    await h.settle()
    assert said(h, job) == "a model's answer"
    assert len(slow.calls) == 1
    assert job_dones(h) == []
    assert "you are on another line now" not in users(h)
    assert len(users(h)) == 1, "nothing is sent"
    assert job in h.session.cursors()
    await h.send("list, then cancel")
    await h.settle()
    assert listed(h) == [
        f"job:0:1  on cursor {job}  moved off its line, unfinished  reports to cursor 0  slow: {{}}"
    ]
    assert job_dones(h) == [f"[job:0:1] cancelled by cursor {h.cursor}"]
    assert job not in h.session.cursors()
    await h.close()


@scenario
async def test_cancelling_a_bot_at_rest_closes_its_cursor(tmp_path: Path) -> None:
    """A job at rest (a bot waiting for a message) is closed by `cancel` within the tool call
    itself. The driver goes on: on a loop that starts tasks eagerly, as a terminal UI's does,
    the close happens before the driver has looked at the cursors after the caller's."""
    quiet = "def listen(messages):\n    return 'ack'\n\npre_sample(listen)\n"
    provider = FakeProvider(
        [
            script(quiet, background=True),
            say("started"),
            asks(call("cancel", "c2", job="job:0:1")),
            say("ok"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    await h.send("cancel it")
    await h.settle()
    assert h.session.cursors() == [h.cursor]
    assert job_dones(h) == [f"[job:0:1] cancelled by cursor {h.cursor}"]
    await h.close()


# the label, moved


@scenario
async def test_the_cursor_the_label_is_moved_to_is_the_job_and_the_old_one_no_longer_is(
    tmp_path: Path,
) -> None:
    """Case 6. `set_label` moves `job:0:1` to another cursor on the line while the call runs.
    The new cursor is the job: its step makes the call (a second time), and its end is the
    job's end. The old cursor is now ordinary: its call finishes, it reports nothing and it
    stays open."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider([asks(call("slow", background=True)), say("started"), say("read")])
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    old = h.session.label("job:0:1")
    asked = h.session.tree.walk(h.session.cursor(old).at)[-2].id
    new = await h.client.open(asked)
    await h.client.set_label(new, "job:0:1")
    await h.settle()
    await h.step(new)
    await h.until(lambda: len(slow.calls) == 2)
    let_go(slow)
    await h.settle()
    assert job_dones(h) == ["[job:0:1] slow finished:\nslow done"], "one end, the new cursor's"
    assert users(h).count("[job:0:1] slow finished:\nslow done") == 1
    assert new not in h.session.cursors(), "the job's cursor is closed when it ends"
    assert old in h.session.cursors(), "the cursor that lost the label is left as it is"
    assert outcomes(h.bodies(old)) == [Outcome.Ok("slow done")]
    await h.close()


# script hooks (D37) go by the line, not by the label: pinned, and an open question


@scenario
async def test_a_cursor_on_a_bots_line_runs_the_lines_hook_though_it_is_not_the_bot(
    tmp_path: Path,
) -> None:
    """Case 8. Pins today's behaviour, which is in question: a script's hooks are recorded on
    nodes and read from the walk, so another cursor on a bot's line has its message answered by
    the bot's hook. That hook's `send()` fails there (the cursor has no parent), and the model
    is asked next. `Jobs` takes no part: the bot itself is untouched and still listed."""
    provider = FakeProvider(
        [
            script(BOT, background=True),
            say("started"),
            say("a model's answer, after the hook failed"),
            asks(call("jobs", "c2")),
            say("ok"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    other = await h.client.open(h.session.cursor(bot).at)
    await h.send("ping", cursor=other)
    await h.settle()
    failed = [o for o in outcomes(h.bodies(other)) if isinstance(o, Outcome.Err)]
    assert len(failed) == 1
    assert "this cursor has no parent to send to" in failed[0].error
    assert said(h, other) == "a model's answer, after the hook failed"
    assert users(h) == ["go"], "nothing reaches the bot's parent from the other cursor"
    assert job_dones(h) == []
    await h.send("list")
    await h.settle()
    assert listed(h) == [
        f"job:0:1  on cursor {bot}  waiting for messages (listen)  reports to cursor 0  "
        f"code: {' '.join(BOT.split())}"
    ]
    await h.close()


@scenario
async def test_a_bot_moved_off_its_line_leaves_its_hook_behind(tmp_path: Path) -> None:
    """Case 8, the other way. Pins today's behaviour, which is in question: moved to another
    line, the bot's cursor no longer has the hook (it is on the line it left), so its message is
    answered by the model."""
    provider = FakeProvider([script(BOT, background=True), say("started"), say("a model's answer")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    await h.go_to(h.session.cursor(h.cursor).at, cursor=bot)
    await h.send("ping", cursor=bot)
    await h.settle()
    assert said(h, bot) == "a model's answer"
    assert users(h) == ["go"]
    assert job_dones(h) == []
    await h.close()


# what a cursor on a job's line starts


@scenario
async def test_what_a_cursor_on_a_jobs_line_starts_reports_to_that_cursor(tmp_path: Path) -> None:
    """A job's own calls report past it, to its parent (it cannot read). A cursor that is only
    on the job's line can read: what it starts is labelled for it and reports to it."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    quick = FakeTool("quick", "quick done")
    provider = FakeProvider(
        [
            asks(call("slow", background=True)),
            say("started"),
            asks(call("quick", "c2", background=True)),
            say("started one of my own"),
            say("read it"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow, quick], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    job = h.session.label("job:0:1")
    asked = h.session.tree.walk(h.session.cursor(job).at)[-2].id
    other = await h.client.open(asked)
    await h.send("start one", cursor=other)
    await h.settle()
    mine = f"[job:{other}:1] quick finished:\nquick done"
    assert mine in [b.text for b in h.bodies(other) if isinstance(b, Body.User)]
    assert mine not in users(h)
    let_go(slow)
    await h.settle()
    await h.close()
