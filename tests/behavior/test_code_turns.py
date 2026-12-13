"""The `code` calls of one reply run in the order the reply lists them, one at a time, each from
the state the one before it left (D35 section 4, as a notebook's cells do). A background one
takes its turn only to start: the state it starts from is fixed then and recorded on its `job`
node, and the next call goes on while it runs (D36 section 4)."""

import json
from pathlib import Path

from fakes import FakeProvider, FakeTool, Gate
from harness import Harness, say, scenario
from test_jobs_edges import asks, call, let_go, outcomes, script, users

from tau import Body, CallDraft, CodeMode, Jobs, NodeHandle, Outcome


class HoldsFirst:
    """A guard that holds the call `c1` at its `pre_tool` until `gate` opens: without turns, a
    later `code` call of the reply would pass it and run first."""

    name = "holds_first"

    def __init__(self, gate: Gate) -> None:
        self.gate = gate

    async def pre_tool(self, node: NodeHandle, call: CallDraft) -> str | None:
        if call.id == "c1":
            await self.gate.wait()
        return None


@scenario
async def test_a_later_code_call_waits_for_an_earlier_one_held_before_it_runs(
    tmp_path: Path,
) -> None:
    gate = Gate()
    provider = FakeProvider(
        [
            asks(call("code", "c1", source="x = 'first'"), call("code", "c2", source="print(x)")),
            say("done"),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, extensions=[CodeMode(), HoldsFirst(gate)], gates=[gate]
    )
    await h.send("go")
    await h.until(lambda: gate.held == 1)
    gate.release()
    await h.settle()
    assert outcomes(h.bodies()) == [
        Outcome.Ok("(the script printed nothing and its last line has no value)"),
        Outcome.Ok("first"),
    ]
    await h.close()


@scenario
async def test_a_later_code_call_does_not_run_while_an_earlier_one_runs(tmp_path: Path) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider(
        [
            asks(
                call("code", "c1", source="slow()\nx = 'first'"),
                call("code", "c2", source="print(x)"),
            ),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, tools=[slow], extensions=[CodeMode()])
    await h.send("go")
    await h.until(lambda: slow.gate is not None and slow.gate.held == 1)
    let_go(slow)
    await h.settle()
    assert outcomes(h.bodies())[-1] == Outcome.Ok("first")
    await h.close()


STARTER = "def twice(x):\n    return x * 2\n\nbase = 20"
USES = "print(twice(base) + 2)"


async def jobs_harness(
    tmp_path: Path, *replies: object, tools: list[object] | None = None
) -> Harness:
    return await Harness.create(
        tmp_path,
        provider=FakeProvider([*replies]),  # pyright: ignore[reportArgumentType]
        tools=tools or [],  # pyright: ignore[reportArgumentType]
        extensions=[CodeMode(), Jobs()],
    )


@scenario
async def test_a_job_started_in_the_batch_of_the_script_that_defined_what_it_uses(
    tmp_path: Path,
) -> None:
    h = await jobs_harness(
        tmp_path,
        asks(call("code", "c1", source=STARTER), call("code", "c2", source=USES, background=True)),
        say("started"),
        say("read"),
    )
    await h.send("go")
    await h.settle()
    assert "[job:0:1] code finished:\n42" in users(h)
    await h.close()


def job_state(h: Harness) -> int | None:
    (job,) = [n for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == "job"]
    assert isinstance(job.body, Body.Custom)
    return json.loads(job.body.data)["state"]


@scenario
async def test_a_job_starts_from_what_was_left_before_its_turn_not_from_a_later_call(
    tmp_path: Path,
) -> None:
    """`x` is 1 from an earlier turn; the reply starts a job that prints it, then sets it to 2.
    The job starts from the state of its turn, which its `job` node records."""
    h = await jobs_harness(
        tmp_path,
        script("x = 1"),
        say("set"),
        asks(
            call("code", "c1", source="print(x)", background=True),
            call("code", "c2", source="x = 2"),
        ),
        say("started"),
        say("read"),
    )
    for text in ("one", "two"):
        await h.send(text)
        await h.settle()
    assert "[job:0:1] code finished:\n1" in users(h)
    recorded = job_state(h)
    assert recorded is not None
    first = h.session.tree.node(recorded)
    assert isinstance(first.body, Body.Custom)
    assert first.body.kind == "code_state", "the earlier turn's state"
    await h.close()


@scenario
async def test_what_the_starters_batch_left_wins_over_an_older_state_on_the_jobs_line(
    tmp_path: Path,
) -> None:
    h = await jobs_harness(
        tmp_path,
        script(STARTER),
        say("defined"),
        asks(
            call("code", "c2", source="base = 40"),
            call("code", "c3", source=USES, background=True),
        ),
        say("started"),
        say("read"),
    )
    for text in ("one", "two"):
        await h.send(text)
        await h.settle()
    assert "[job:0:1] code finished:\n82" in users(h)
    await h.close()


@scenario
async def test_a_job_with_no_state_before_it_records_none_and_starts_empty(tmp_path: Path) -> None:
    probe = "try:\n    x\nexcept NameError:\n    print('empty')"
    h = await jobs_harness(tmp_path, script(probe, background=True), say("started"), say("read"))
    await h.send("go")
    await h.settle()
    assert job_state(h) is None
    assert "[job:0:1] code finished:\nempty" in users(h)
    await h.close()


@scenario
async def test_a_job_cut_off_by_a_restart_and_stepped_starts_again_from_its_recorded_state(
    tmp_path: Path,
) -> None:
    """The job waits in its script while the reply's next call sets `x` to 2; a restart cuts it
    off, and stepping it runs its script again from the state its `job` node recorded."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    h = await jobs_harness(
        tmp_path,
        script("x = 1"),
        say("set"),
        asks(
            call("code", "c1", source="slow()\nprint(x)", background=True),
            call("code", "c2", source="x = 2"),
        ),
        say("started"),
        say("read"),
        tools=[slow],
    )
    for text in ("one", "two"):
        await h.send(text)
        await h.settle()
    assert slow.gate is not None
    assert slow.gate.held == 1
    job = h.session.label("job:0:1")
    await h.crash()
    let_go(slow)  # first: the crash leaves the cut-off script's call waiting at the gate
    await h.settle()
    await h.step(job)
    await h.settle()
    assert len(slow.calls) == 2
    assert "[job:0:1] code finished:\n1" in users(h)
    await h.close()


def code_states(h: Harness) -> list[int]:
    found = (n for n in h.nodes() if isinstance(n.body, Body.Custom))
    return [n.id for n in found if isinstance(n.body, Body.Custom) and n.body.kind == "code_state"]


@scenario
async def test_a_job_whose_script_changes_nothing_writes_no_state(tmp_path: Path) -> None:
    """A job's script starts from its starter's state; one that only reads it leaves no copy
    of it (a tree of jobs would otherwise write the starter's variables once per job)."""
    h = await jobs_harness(
        tmp_path,
        script(STARTER),
        say("set"),
        asks(call("code", "c1", source=USES, background=True)),
        say("started"),
        say("read"),
    )
    for text in ("one", "two"):
        await h.send(text)
        await h.settle()
    assert "[job:0:1] code finished:\n42" in users(h)
    assert code_states(h) == [job_state(h)], "only the starter's state, which the job read"
    await h.close()
