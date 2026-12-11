"""Which cursor is a job, and what makes a bot (D36 sections 2 and 3, D37, D39 section 4; all
proposed): the label is the job, and what it is is read from its reference walk.

A job's cursor carries its label (`job:P:N`) and refers to its `job` node; a script's hooks are
appended to the reference of the cursor that installed them. Where a cursor stands says nothing
about what it is: a cursor without the label is an ordinary cursor wherever it is, a job's line
included, and runs no bot's hook; the job's cursor moved to another line goes on working there,
hooks and all. Each test here is one case of that; two pin what core does today on a batch
another cursor is running."""

from pathlib import Path

from fakes import FakeProvider, FakeTool, Gate, Reply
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


def bot_said(h: Harness, cursor: int) -> str:
    """The text of the reply the cursor is on, and that a hook (not a model) wrote it."""
    node = h.session.tree.node(h.session.cursor(cursor).at)
    assert node.by == Author.Extension("code"), node.by
    assert isinstance(node.body, Body.Assistant)
    return "".join(p.text for p in node.body.parts if isinstance(p, Part.Text))


BOT = """
def listen(messages):
    send("heard " + messages[-1]["text"])
    return "ack"

pre_sample(listen)
"""


async def a_bot(tmp_path: Path, *after: Reply) -> tuple[Harness, FakeProvider, int]:
    """A session whose cursor 0 started `BOT` in the background, at rest and waiting."""
    provider = FakeProvider([script(BOT, background=True), say("started"), *after])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    return h, provider, h.session.label("job:0:1")


# a cursor without the label, on a job's line


@scenario
async def test_the_users_cursor_on_a_running_jobs_line_is_answered_by_the_model(
    tmp_path: Path,
) -> None:
    """The user's own cursor, moved onto the line of a job that is still running, is not the
    job: its message is answered by the model, and the job goes on and reports once."""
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
    """The same once the job is over: the line is history like any other."""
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
async def test_a_one_shot_job_is_untouched_by_the_cursors_put_on_its_line(tmp_path: Path) -> None:
    """A cursor opened on the `job` node itself and the user's cursor moved onto the job's line
    are both answered by the model; the job makes its call once, reports once and is closed."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider(
        [
            asks(call("slow", background=True)),
            say("started"),
            say("on the job node"),
            say("on the line"),
            say("read"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    await h.settle()
    job = h.session.label("job:0:1")
    walk = h.session.tree.walk(h.session.cursor(job).at)
    on_node = await h.client.open(walk[-3].id)  # the `job` node
    await h.send("what is this?", cursor=on_node)
    await h.settle()
    await h.go_to(walk[-2].id)
    await h.send("and this?")
    await h.settle()
    assert said(h, on_node) == "on the job node"
    assert said(h, None) == "on the line"
    let_go(slow)
    await h.settle()
    assert len(slow.calls) == 1
    assert job_dones(h) == ["[job:0:1] slow finished:\nslow done"]
    assert users(h).count("[job:0:1] slow finished:\nslow done") == 1
    assert h.session.cursors() == [h.cursor, on_node], "the job's cursor alone is closed"
    await h.close()


@scenario
async def test_a_bare_step_on_an_unanswered_batch_runs_it_again_on_any_cursor(
    tmp_path: Path,
) -> None:
    """Pins core, not `Jobs` (which is not loaded): a cursor opened on a batch another cursor is
    still running stands at "run the tools", and a bare step runs them, a second time, onto a
    branch of its own (D39, "not decided")."""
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
    """The same on a job's line. Core runs the call again for the unlabelled cursor, as it does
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


# the job's cursor, moved


@scenario
async def test_a_jobs_cursor_moved_is_still_the_job_listed_and_cancelled(tmp_path: Path) -> None:
    """A job cut off by a restart is at rest with its call made. Moved to another line, it is
    still the job: `jobs()` lists it as it would on its line, and `cancel` ends it."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider(
        [
            asks(call("slow", background=True)),
            say("started"),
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
    await h.send("list, then cancel")
    await h.settle()
    assert listed(h) == [
        f"job:0:1  on cursor {job}  at rest, unfinished  reports to cursor 0  slow: {{}}"
    ]
    assert job_dones(h) == [f"[job:0:1] cancelled by cursor {h.cursor}"]
    assert job not in h.session.cursors()
    assert len(slow.calls) == 1
    await h.close()


@scenario
async def test_a_moved_job_that_made_its_call_takes_no_message_and_asks_no_model(
    tmp_path: Path,
) -> None:
    """The same cut-off job, moved and sent a message: what it is comes from its reference walk,
    which says it made its call, so it is not answered by a model and the call is not made
    again. It is halted as it would be on its line, and that ends it: its starter is told."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider([asks(call("slow", background=True)), say("started"), say("read")])
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    await h.crash()
    await h.settle()
    job = h.session.label("job:0:1")
    await h.go_to(h.session.cursor(h.cursor).at, cursor=job)
    await h.send("you are on another line now", cursor=job)
    await h.settle()
    halted = "job:0:1 has made its call: a job with no hook takes no other message"
    assert len(slow.calls) == 1
    assert len(provider.requests) == 3, "no model was asked for the job"
    assert job_dones(h) == [f"[job:0:1] slow was halted: {halted}"]
    assert users(h)[-1] == f"[job:0:1] slow was halted: {halted}"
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
async def test_the_label_moved_with_the_jobs_reference_makes_that_cursor_the_job(
    tmp_path: Path,
) -> None:
    """`set_label` moves `job:0:1` to another cursor while the call runs, and that cursor is
    given the `job` node as its reference: it is the job. Its reference walk says no call was
    made, so its step makes the call (a second time), and its end is the job's end. The old
    cursor is now ordinary: its call finishes, it reports nothing and it stays open."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider([asks(call("slow", background=True)), say("started"), say("read")])
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    old = h.session.label("job:0:1")
    walk = h.session.tree.walk(h.session.cursor(old).at)
    new = await h.client.open(walk[-2].id)
    await h.client.set_label(new, "job:0:1")
    await h.client.set_reference(new, walk[-3].id)  # the `job` node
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


@scenario
async def test_the_label_moved_alone_halts_the_cursor_and_says_why(tmp_path: Path) -> None:
    """The label moved to a cursor with no reference: it carries the job, and nothing says what
    the job runs, so its step is halted naming what is missing. No model is asked."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider([asks(call("slow", background=True)), say("started"), say("read")])
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    old = h.session.label("job:0:1")
    new = await h.client.open(h.session.cursor(h.cursor).at)
    await h.client.set_label(new, "job:0:1")
    await h.send("run", cursor=new)
    await h.settle()
    assert (await h.view(new)).ending == Ending.Halted(
        "this cursor carries job:0:1 but its reference walk has no job node for it: "
        "set its reference to the job's"
    )
    assert len(provider.requests) == 2
    let_go(slow)
    await h.settle()
    assert job_dones(h) == [], "the old cursor is not the job: its end is not the job's"
    assert old in h.session.cursors()
    await h.close()


# script hooks (D37) go with the cursor, not the line


@scenario
async def test_a_cursor_on_a_bots_line_does_not_run_the_bots_hook(tmp_path: Path) -> None:
    """Another cursor on a bot's line has no hooks (it was opened with no reference): its message
    is answered by the model. The bot is untouched and still listed as waiting."""
    h, _, bot = await a_bot(tmp_path, say("a model's answer"), asks(call("jobs", "c2")), say("ok"))
    other = await h.client.open(h.session.cursor(bot).at)
    await h.send("ping", cursor=other)
    await h.settle()
    assert said(h, other) == "a model's answer"
    assert outcomes(h.bodies(other)) == outcomes(h.bodies(bot)), "no hook call of its own"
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
async def test_a_bot_moved_to_another_line_answers_there_with_its_hook(tmp_path: Path) -> None:
    """The watcher: a bot moved to another line keeps its hook. A message to it is written where
    it now stands, its hook answers (its function is not defined there: the definition carries
    its source), and the reply lands there too. No model is asked."""
    h, provider, bot = await a_bot(tmp_path, say("read"))
    there = h.session.cursor(h.cursor).at
    await h.go_to(there, cursor=bot)
    await h.send("ping", cursor=bot)
    await h.settle()
    assert bot_said(h, bot) == "ack"
    walk = [n.id for n in h.session.tree.walk(h.session.cursor(bot).at)]
    assert there in walk, "the message and the reply are below where the bot was moved"
    assert users(h)[-1] == "[job:0:1] heard ping"
    assert len(provider.requests) == 3, "the bot asked no model"
    assert job_dones(h) == []
    assert bot in h.session.cursors()
    await h.close()


@scenario
async def test_a_moved_bot_keeps_its_hook_and_job_across_a_restart(tmp_path: Path) -> None:
    h, _, bot = await a_bot(tmp_path, say("read"), asks(call("jobs", "c2")), say("ok"))
    await h.go_to(h.session.cursor(h.cursor).at, cursor=bot)
    await h.crash()
    await h.settle()
    await h.send("ping", cursor=bot)
    await h.settle()
    assert bot_said(h, bot) == "ack"
    assert users(h)[-1] == "[job:0:1] heard ping"
    await h.send("list")
    await h.settle()
    assert listed(h) == [
        f"job:0:1  on cursor {bot}  waiting for messages (listen)  reports to cursor 0  "
        f"code: {' '.join(BOT.split())}"
    ]
    await h.close()


@scenario
async def test_a_bot_closed_and_reopened_keeps_its_hook(tmp_path: Path) -> None:
    """`reopen` carries the closed cursor's labels and its reference, so the new cursor is the
    bot, hooks and all."""
    h, _, bot = await a_bot(tmp_path, say("read"))
    await h.client.close_cursor(bot)
    assert job_dones(h) == [], "closing a bot at rest does not end the job"
    again = await h.client.reopen(bot)
    assert h.session.label("job:0:1") == again
    await h.send("ping", cursor=again)
    await h.settle()
    assert bot_said(h, again) == "ack"
    assert users(h)[-1] == "[job:0:1] heard ping"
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
