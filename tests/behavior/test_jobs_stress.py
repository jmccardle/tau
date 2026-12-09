"""Stress of background jobs (D36), script hooks (D37) and code mode (D38): jobs that finish in
every order, a cancel while a hook runs or from inside one, jobs and hooks that raise, a resume
with jobs in flight, a fork while a job runs, and start-and-cancel churn that must leave no task,
thread or descriptor behind (TAU-f).

The order and the seeds are random (pytest-randomly): a failure names its seed in the header."""

import asyncio
import os
import random
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from fakes import FakeProvider, FakeTool, Gate, Reply
from harness import Harness, say, scenario
from test_jobs_edges import asks, call, let_go, outcomes, script, users

from tau import Body, CodeMode, Ending, Jobs, Outcome, Stop

N = 8
"""How many jobs run together."""


def pool(count: int) -> list[Reply]:
    """Replies for a cursor that is woken once per message and answers each with text."""
    return [say(f"r{n}") for n in range(count)]


def gated(count: int) -> list[FakeTool]:
    """`count` tools `w0`, `w1`, ... each held at a gate of its own."""
    return [FakeTool(f"w{n}", f"done {n}", gate=Gate()) for n in range(count)]


def finished(h: Harness) -> list[str]:
    """The tools whose jobs reported, in the order the reports arrived."""
    return [
        t.split("] ")[1].split(" ")[0]
        for t in users(h)
        if t.endswith(tuple(f"done {n}" for n in range(N)))
    ]


def starts(count: int) -> Reply:
    return asks(*(call(f"w{n}", f"c{n}", background=True) for n in range(count)))


# concurrent jobs


@scenario
async def test_eight_jobs_finish_in_any_order_and_each_reports_once(tmp_path: Path) -> None:
    tools = gated(N)
    provider = FakeProvider([starts(N), *pool(3 * N)])
    h = await Harness.create(tmp_path, provider=provider, tools=tools, extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: all(len(t.calls) == 1 for t in tools))
    assert sorted(c for c in h.session.cursors() if c != h.cursor) == list(range(1, N + 1))
    labels = [f"job:0:{n}" for n in range(1, N + 1)]
    assert sorted(
        o.value.split(" ")[0] for o in outcomes(h.bodies()) if isinstance(o, Outcome.Ok)
    ) == sorted(labels)
    order = list(range(N))
    random.shuffle(order)
    for n in order:
        let_go(tools[n])
        await h.settle()
    reports = [t for t in users(h) if t.startswith("[job:")]
    assert [r.rsplit(" ", 1)[1] for r in reports] == [str(n) for n in order], (
        "in the order they ended"
    )
    assert len(set(reports)) == N
    assert h.session.cursors() == [h.cursor], "every job's cursor is closed"
    await h.close()


@scenario
async def test_eight_jobs_released_at_once_all_report_and_none_twice(tmp_path: Path) -> None:
    tools = gated(N)
    provider = FakeProvider([starts(N), *pool(3 * N)])
    h = await Harness.create(tmp_path, provider=provider, tools=tools, extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: all(len(t.calls) == 1 for t in tools))
    for t in tools:
        let_go(t)
    await h.settle()
    reports = sorted(t for t in users(h) if t.startswith("[job:"))
    assert reports == sorted(f"[job:0:{n + 1}] w{n} finished:\ndone {n}" for n in range(N))
    assert h.session.cursors() == [h.cursor]
    await h.close()


@scenario
async def test_eight_jobs_some_raise_and_the_others_still_report(tmp_path: Path) -> None:
    tools: list[FakeTool] = [
        FakeTool(f"w{n}", RuntimeError(f"bad {n}") if n % 2 else f"done {n}", gate=Gate())
        for n in range(N)
    ]
    provider = FakeProvider([starts(N), *pool(3 * N)])
    h = await Harness.create(tmp_path, provider=provider, tools=tools, extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: all(len(t.calls) == 1 for t in tools))
    order = list(range(N))
    random.shuffle(order)
    for n in order:
        let_go(tools[n])
        await h.settle()
    reports = [t for t in users(h) if t.startswith("[job:")]
    assert len(reports) == N
    for n in range(N):
        mine = next(r for r in reports if f" w{n} " in r)
        assert (f"failed:\nRuntimeError: bad {n}" in mine) == bool(n % 2), mine
    assert h.session.cursors() == [h.cursor]
    await h.close()


SIX = """
for n in range(6):
    sleep(0.0005 * (n % 3))
    send("tick " + str(n))
"six"
"""


@scenario
async def test_scripted_jobs_that_send_while_they_run_interleave_without_loss(
    tmp_path: Path,
) -> None:
    sources = [SIX.replace("six", f"s{n}") for n in range(N)]
    provider = FakeProvider(
        [
            asks(*(call("code", f"c{n}", source=sources[n], background=True) for n in range(N))),
            *pool(8 * N),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    said = users(h)
    for n in range(1, N + 1):
        ticks = [t for t in said if t.startswith(f"[job:0:{n}] tick")]
        assert ticks == [f"[job:0:{n}] tick {k}" for k in range(6)], "each job's own order is kept"
        assert f"[job:0:{n}] code finished:\ns{n - 1}" in said
    assert h.session.cursors() == [h.cursor]
    await h.close()


# cancel and hooks


BOT = """
def hook(messages):
    for m in messages:
        if "work" in m["text"]:
            while True:
                mark()
                sleep(0.001)
        if "bye" in m["text"]:
            unhook(hook)
            return "bye"

pre_sample(hook)
"""


@scenario
async def test_cancel_while_a_hook_is_running_ends_it_and_closes_the_cursor(tmp_path: Path) -> None:
    gate = Gate()
    mark = FakeTool("mark", "marked")
    provider = FakeProvider(
        [
            script(BOT, background=True),
            asks(call("send", "c2", text="work", to=1)),
            Reply([call("cancel", "c3", job="job:0:1")], Stop.Tools, gate=gate),
            say("cancelled"),
            *pool(4),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[mark], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await soon(lambda: len(provider.requests) == 3 and len(mark.calls) > 3)
    gate.release()
    await h.settle()
    assert outcomes(h.bodies())[-1] == Outcome.Ok("job:0:1 cancelled")
    assert h.session.cursors() == [h.cursor]
    assert not any(t.startswith("[job:0:1]") for t in users(h)), "a cancelled job reports nothing"
    stopped = len(mark.calls)
    await asyncio.sleep(0.1)
    assert len(mark.calls) <= stopped + 1, "the hook's loop kept running after the cancel"
    await h.close()


WATCHER = """
def hook(messages):
    for m in messages:
        if "kill" in m["text"]:
            return cancel("job:0:2")
        if "me" in m["text"]:
            return cancel("job:0:1")

pre_sample(hook)
"""


@scenario
async def test_a_hook_cancels_another_job_and_cannot_cancel_itself(tmp_path: Path) -> None:
    victim = FakeTool("victim", "never", gate=Gate())
    provider = FakeProvider(
        [
            asks(
                call("code", "c1", source=WATCHER, background=True),
                call("victim", "c2", background=True),
            ),
            say("started"),
            asks(call("send", "c3", text="kill", to=1)),
            say("sent"),
            asks(call("send", "c4", text="me", to=1)),
            say("sent again"),
            *pool(6),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[victim], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    assert h.session.cursors() == [0, 1, 2]
    await h.send("kill it")
    await h.settle()
    assert h.session.cursors() == [0, 1], "the hook cancelled the other job"
    assert not any("victim" in t for t in users(h)), "a cancelled job reports nothing"
    await h.send("now yourself")
    await h.settle()
    said = users(h)
    assert any("a hook failed" in t and "a job ends itself by finishing" in t for t in said), said
    assert h.session.cursors() == [0, 1], "the bot stays: a failed hook does not end it"
    await h.close()


RAISER = """
def hook(messages):
    raise KeyError("always")

pre_sample(hook)
"""


@scenario
async def test_a_hook_that_raises_every_time_reports_each_and_the_bot_stays(tmp_path: Path) -> None:
    sends = [asks(call("send", f"s{n}", text=f"m{n}", to=1)) for n in range(1, 11)]
    provider = FakeProvider(
        [script(RAISER, background=True), *[x for s in sends for x in (s, say("."))], *pool(30)]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    await h.send("again")
    await h.settle()
    failures = [t for t in users(h) if t.startswith("[job:0:1] a hook failed")]
    assert len(failures) >= 1
    assert all("KeyError" in t for t in failures)
    assert h.session.label("job:0:1") in h.session.cursors()
    assert threading.active_count() < 20
    await h.close()


@scenario
async def test_a_job_whose_script_raises_reports_the_error_and_closes(tmp_path: Path) -> None:
    provider = FakeProvider(
        [script("raise RuntimeError('x')", background=True), say("s"), say("t")]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    assert users(h)[1].startswith("[job:0:1] code failed:\nRuntimeError: x")
    assert h.session.cursors() == [h.cursor]
    await h.close()


@scenario
async def test_a_cancel_and_a_finish_in_the_same_turn_report_at_most_once(tmp_path: Path) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    gate = Gate()
    provider = FakeProvider(
        [
            asks(call("slow", background=True)),
            Reply([call("cancel", "c2", job="job:0:1")], Stop.Tools, gate=gate),
            say("ok"),
            *pool(4),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1 and len(provider.requests) == 2)
    let_go(slow)
    gate.release()
    await h.settle()
    reports = [t for t in users(h) if t.startswith("[job:0:1]")]
    assert len(reports) <= 1, reports
    assert h.session.cursors() == [h.cursor]
    dones = [n for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == "job_done"]
    assert len(dones) == 1, "the job is ended once"
    await h.close()


# fork and resume


@scenario
async def test_a_cursor_forked_while_a_job_runs_starts_jobs_of_its_own(tmp_path: Path) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    other = FakeTool("other", "other done", gate=Gate())
    provider = FakeProvider(
        [
            asks(call("slow", background=True)),
            say("started"),
            asks(call("other", "c2", background=True)),
            say("forked started"),
            *pool(8),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow, other], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    at = h.session.cursor(h.cursor).at
    fork = await h.client.open(at)
    await h.send("on the fork", cursor=fork)
    await h.settle()
    assert h.session.label("job:0:1") != h.session.label(f"job:{fork}:1")
    let_go(other)
    await h.settle()
    assert f"[job:{fork}:1] other finished:\nother done" in [
        b.text for b in h.bodies(fork) if isinstance(b, Body.User)
    ]
    assert not any("other done" in t for t in users(h)), (
        "the fork's job does not report to the line"
    )
    let_go(slow)
    await h.settle()
    assert "[job:0:1] slow finished:\nslow done" in users(h)
    await h.close()


@scenario
async def test_a_fork_of_a_running_jobs_cursor_does_not_end_the_job_early(tmp_path: Path) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider([asks(call("slow", background=True)), say("started"), *pool(4)])
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    job = h.session.label("job:0:1")
    at = h.session.cursor(job).at
    fork = await h.client.open(at)
    await h.send("is it done?", cursor=fork)
    await h.settle()
    let_go(slow)
    await h.settle()
    assert users(h) == ["go", "[job:0:1] slow finished:\nslow done"], users(h)
    await h.close()


@scenario
async def test_a_fork_made_before_a_jobs_call_does_not_run_the_call_again(tmp_path: Path) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider([asks(call("slow", background=True)), say("started"), *pool(4)])
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    job = h.session.label("job:0:1")
    asked = h.session.tree.walk(h.session.cursor(job).at)[-2].id  # the message that began it
    fork = await h.client.open(asked)
    await h.send("again", cursor=fork)
    let_go(slow)
    await h.settle()
    assert len(slow.calls) == 1, "the call is made once"
    assert users(h) == ["go", "[job:0:1] slow finished:\nslow done"]
    await h.close()


@scenario
async def test_a_resumed_job_comes_back_at_rest_and_unfinished_and_jobs_shows_it(
    tmp_path: Path,
) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider(
        [asks(call("slow", background=True)), say("started"), asks(call("jobs", "c2")), say("ok")]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    assert h.session.cursor(1).busy
    await h.crash()
    await h.settle()
    assert h.session.cursors() == [0, 1]
    assert not h.session.cursor(1).busy
    await h.send("list")
    await h.settle()
    listed = outcomes(h.bodies())[-1]
    assert listed == Outcome.Ok(
        "job:0:1  on cursor 1  at rest, unfinished  reports to cursor 0  slow: {}"
    )
    assert users(h) == ["go", "list"], "nothing reports: the job was cut off"
    await h.close()


@scenario
async def test_a_resumed_job_that_is_stepped_runs_its_call_again_and_then_reports(
    tmp_path: Path,
) -> None:
    """Pins what stepping a job cut off does: the call is made again (a tool with an effect
    makes it twice), and the job then ends as any does."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider([asks(call("slow", background=True)), say("started"), *pool(4)])
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    await h.crash()
    await h.settle()
    let_go(slow)
    await h.step(1)
    await h.settle()
    assert len(slow.calls) == 2
    assert "[job:0:1] slow finished:\nslow done" in users(h)
    assert h.session.cursors() == [h.cursor]
    await h.close()


@scenario
async def test_a_resumed_bot_keeps_its_hook_and_answers_a_message(tmp_path: Path) -> None:
    listener = """
def listen(messages):
    if any("stop" in m["text"] for m in messages):
        unhook(listen)
        return "stopped"

pre_sample(listen)
"""
    provider = FakeProvider(
        [
            script(listener, background=True),
            say("started"),
            asks(call("jobs", "c2")),
            asks(call("send", "c3", text="stop", to=1)),
            *pool(4),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    await h.crash()
    await h.settle()
    await h.send("list")
    await h.settle()
    listed = [
        o for o in outcomes(h.bodies()) if isinstance(o, Outcome.Ok) and "reports to" in o.value
    ]
    assert "waiting for messages (listen)" in listed[0].value
    assert "[job:0:1] code finished:\nstopped" in users(h)
    assert h.session.cursors() == [h.cursor]
    await h.close()


# churn


async def soon(ready: Callable[[], bool], seconds: float = 20.0) -> None:
    """Wait, on the clock, for `ready()`: what a script's own thread does takes real time, which
    `Harness.until`'s passes of the loop do not give it."""
    deadline = time.monotonic() + seconds
    while not ready():
        if time.monotonic() > deadline:
            raise AssertionError(f"not ready after {seconds} s")
        await asyncio.sleep(0.005)


def fds() -> int:
    return len(os.listdir("/proc/self/fd"))


CHURN = """
for n in range(ROUNDS):
    name = tool(background=True).split()[0]
    cancel(name)
"""

CHURN_CODE = """
for n in range(ROUNDS):
    name = code(source="while True:\\n    sleep(0.001)", background=True).split()[0]
    sleep(0.0005)
    cancel(name)
"""


@pytest.mark.parametrize("source", [CHURN, CHURN_CODE], ids=["tool", "script"])
@scenario
async def test_two_hundred_starts_and_cancels_leak_no_task_thread_or_descriptor(
    tmp_path: Path, source: str
) -> None:
    tool = FakeTool("tool", "never", gate=Gate())
    provider = FakeProvider(
        [
            script(source.replace("ROUNDS", "5")),
            say("warm"),
            script(source.replace("ROUNDS", "200")),
            say("done"),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[tool], extensions=[CodeMode(), Jobs()]
    )
    await h.send("warm up")
    await h.settle()
    await asyncio.sleep(0.05)
    tasks, threads, files = len(asyncio.all_tasks()), threading.active_count(), fds()
    await h.send("churn")
    await h.settle()
    await asyncio.sleep(0.2)
    assert h.session.cursors() == [h.cursor], "every job's cursor is closed"
    assert len(asyncio.all_tasks()) <= tasks, "tasks left behind"
    assert threading.active_count() <= threads + 3, "threads left behind"
    assert fds() <= files + 2, "descriptors left behind"
    jobs = [n for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == "job"]
    done = [n for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == "job_done"]
    assert (len(jobs), len(done)) == (205, 205), "each is cancelled, and once"
    await h.close()


@scenario
async def test_a_fork_at_the_first_message_never_makes_the_call_again(tmp_path: Path) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider([asks(call("slow", background=True)), say("started"), *pool(4)])
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    job = h.session.label("job:0:1")
    asked = h.session.tree.walk(h.session.cursor(job).at)[-2].id
    for _ in range(3):
        fork = await h.client.open(asked)
        await h.send("again", cursor=fork)
        await h.settle()
    assert len(slow.calls) == 1, "forks never re-issue the call"
    let_go(slow)
    await h.settle()
    assert len(slow.calls) == 1
    await h.close()


@scenario
async def test_halting_a_fork_leaves_the_job_running_and_its_result_delivered(
    tmp_path: Path,
) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider([asks(call("slow", background=True)), say("started"), *pool(4)])
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    job = h.session.label("job:0:1")
    fork = await h.client.open(h.session.cursor(job).at)
    await h.send("hello?", cursor=fork)
    await h.settle()
    assert h.session.cursor(job).busy, "the job's cursor is still running its call"
    assert len(slow.calls) == 1
    let_go(slow)
    await h.settle()
    assert users(h) == ["go", "[job:0:1] slow finished:\nslow done"], users(h)
    await h.close()


def job_dones(h: Harness) -> list[object]:
    return [n for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == "job_done"]


@scenario
async def test_jobs_lists_only_the_labelled_cursor_and_cancel_ends_that_one(
    tmp_path: Path,
) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider(
        [
            asks(call("slow", background=True)),
            say("started"),
            asks(call("jobs", "c2")),
            asks(call("cancel", "c3", job="job:0:1")),
            *pool(4),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    job = h.session.label("job:0:1")
    walk = h.session.tree.walk(h.session.cursor(job).at)
    fork = await h.client.open(walk[-2].id)  # the job's first message
    await h.send("hi", cursor=fork)
    await h.settle()
    await h.send("list")
    await h.settle()
    listed = [
        o.value for o in outcomes(h.bodies()) if isinstance(o, Outcome.Ok) and "reports to" in o.value
    ]
    assert len(listed) == 1 and listed[0].count("job:0:1") == 1 and f"on cursor {job}" in listed[0]
    assert len(job_dones(h)) == 1, "cancel wrote one job_done"
    assert job not in h.session.cursors(), "cancel closed the labelled cursor"
    assert fork in h.session.cursors(), "cancel left the fork alone"
    await h.close()


@scenario
async def test_a_copy_of_a_finished_job_is_told_it_is_over(tmp_path: Path) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider([asks(call("slow", background=True)), say("started"), *pool(6)])
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    let_go(slow)
    await h.settle()
    done = job_dones(h)[0].id
    before = len(provider.requests)
    fork = await h.client.open(done)
    await h.send("continue from here", cursor=fork)
    await h.settle()
    ending = (await h.view(fork)).ending
    assert isinstance(ending, Ending.Halted) and "is over" in ending.reason, ending
    assert len(provider.requests) == before and len(slow.calls) == 1 and len(job_dones(h)) == 1
    await h.close()
