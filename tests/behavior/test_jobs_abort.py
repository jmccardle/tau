"""Aborting a job's own cursor from a client ends the job as `cancel` does (D36 section 3), at
rest too: `Jobs.on_abort` (D32 section 4, proposed). A bot between firings is at rest; its abort
ends the bot and its timer, tells its starter, and hangs the `job_done` nodes. A running job's
abort is reported by its last step, once."""

from pathlib import Path

from fakes import FakeProvider, FakeTool, Gate
from harness import Harness, say, scenario
from test_bot_helper import SLOW, open_jobs, replied, waits
from test_jobs_edges import script, users

from tau import Body, CodeMode, Jobs


def done(h: Harness) -> list[str]:
    """What every `job_done` node says, oldest first."""
    return [
        n.body.data
        for n in h.nodes()
        if isinstance(n.body, Body.Custom) and n.body.kind == "job_done"
    ]


@scenario
async def test_aborting_a_bot_at_rest_ends_it_and_its_timer_and_tells_its_starter(
    tmp_path: Path,
) -> None:
    provider = FakeProvider([script(SLOW, background=True), say("started"), say("noted")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await waits(h, lambda: open_jobs(h) == ["job:0:1", "job:1:1"], "the bot and its timer")
    await waits(h, lambda: replied(h) == "started", "the start read")
    bot, timer = h.session.label("job:0:1"), h.session.label("job:1:1")
    await waits(h, lambda: not h.session.cursor(bot).busy, "the bot at rest")
    await h.abort(bot)
    await waits(h, lambda: replied(h) == "noted", "the starter told")
    await h.settle()
    assert bot not in h.session.cursors()
    assert timer not in h.session.cursors()
    assert open_jobs(h) == []
    assert users(h) == ["go", "[job:0:1] code was aborted"]
    assert done(h) == [
        "[job:1:1] cancelled: its bot job:0:1 was aborted",
        "[job:0:1] code was aborted",
    ]
    await h.close()


@scenario
async def test_aborting_a_running_job_reports_it_once(tmp_path: Path) -> None:
    """The step the abort ends reports the job; `on_abort`, once the cursor is at rest, finds
    it over and adds nothing."""
    tool = FakeTool("work", "worked", gate=Gate())
    provider = FakeProvider([script("work()", background=True), say("started"), say("noted")])
    h = await Harness.create(
        tmp_path, provider=provider, tools=[tool], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    job = h.session.label("job:0:1")
    assert h.session.cursor(job).busy
    await h.abort(job)
    await h.settle()
    assert job not in h.session.cursors()
    assert done(h) == ["[job:0:1] code was aborted"]
    assert users(h) == ["go", "[job:0:1] code was aborted"]
    await h.close()
