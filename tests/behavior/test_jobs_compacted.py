"""A job whose caller's line is compacted while the job runs (D36 section 3): the caller's cursor
is moved onto a new line, made by hand in the shape `/compact` writes (a summary `User` node under
the prefix, `derived_from` the old line, then a copy of the kept tail, `copied_from` it). The job
goes on, its report reaches the caller where it now stands, and the job's own line and reference
are untouched."""

from pathlib import Path

from fakes import FakeProvider, FakeTool, Gate
from harness import Harness, say, scenario
from test_jobs_edges import asks, call, let_go

from tau import Author, Body, Jobs, Outcome

RUNNING = "job:0:1  on cursor 1  running  reports to cursor 0  slow: {}"


def listed(h: Harness) -> list[str]:
    """What each `jobs()` call answered, oldest first."""
    return [
        outcome.value
        for body in (n.body for n in h.nodes())
        if isinstance(body, Body.Results)
        for call_id, outcome, _ in body.outcomes
        if call_id in {"j1", "j2", "j3"} and isinstance(outcome, Outcome.Ok)
    ]


@scenario
async def test_a_job_whose_callers_line_is_compacted_reports_where_the_caller_now_stands(
    tmp_path: Path,
) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider(
        [
            asks(call("slow", background=True)),
            say("started"),
            asks(call("jobs", "j1")),
            say("listed on the old line"),
            asks(call("jobs", "j2")),
            say("listed on the new line"),
            say("read the report"),
            asks(call("jobs", "j3")),
            say("listed after"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[Jobs()])
    await h.send("go")
    await h.settle()
    job = h.session.label("job:0:1")
    job_line = [n.id for n in h.session.tree.walk(h.session.cursor(job).at)]
    job_reference = h.session.cursor(job).reference
    await h.send("list")
    await h.settle()
    leaf = h.session.cursor(h.cursor).at

    # the compacted line, as `/compact` hangs it: under the prefix (root, config, system)
    walk = h.session.tree.walk(leaf)
    prefix_end = walk[2].id
    assert isinstance(walk[2].body, Body.System)
    summary = h.session.append(
        prefix_end,
        Body.User(
            "The earlier part of this conversation was summarized:\n\n<summary>\nwork\n</summary>"
        ),
        Author.Extension("compaction"),
        0,
        derived_from=leaf,
    )
    tail = h.session.append(summary, walk[-1].body, walk[-1].by, 0, copied_from=leaf)
    await h.go_to(tail)
    await h.settle()

    await h.send("list again")
    await h.settle()
    let_go(slow)
    await h.settle()
    await h.send("after")
    await h.settle()

    assert listed(h) == [RUNNING, RUNNING, "no background jobs are running"]
    now = [n.id for n in h.session.tree.walk(h.session.cursor(h.cursor).at)]
    assert summary in now, "the caller stayed on the compacted line"
    report = next(
        n
        for n in h.nodes()
        if isinstance(n.body, Body.User) and n.body.text.startswith("[job:0:1] slow finished")
    )
    assert report.id in now, "the report reached the caller where it now stands"
    assert leaf not in now
    done = [n for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == "job_done"]
    (job_node,) = [
        i
        for i in job_line
        if isinstance(b := h.session.tree.node(i).body, Body.Custom) and b.kind == "job"
    ]
    assert [d.parent for d in done] == [job_node], "the job is over, once"
    assert job not in h.session.cursors(), "the job's cursor is closed once it reported"
    (answered,) = [
        n
        for n in h.nodes()
        if isinstance(n.body, Body.Results) and n.body.outcomes[0][0] == f"job{job_node}"
    ]
    after = [n.id for n in h.session.tree.walk(answered.id)]
    assert after == [*job_line, answered.id], "the job's own line is untouched"
    assert h.session.reference(job) == job_reference, "and so is its reference"
    await h.close()
