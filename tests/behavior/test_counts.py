"""Counts and the meter (D26 sections 1, 3 and 4): `Cursor.count` with no counter, and with the
test-only counter an extension may offer. Compaction's use of them is `test_compaction_counts.py`.
"""

import asyncio
import json
import random
import time
from pathlib import Path

import pytest
from fakes import FAKE_PROVIDER, Fail, FakeProvider, FakeTool, Reply
from harness import Harness, scenario
from shipped import shipped

from tau import (
    Basis,
    Body,
    CommandFailed,
    Compaction,
    Count,
    CounterAnswer,
    CountJob,
    Cursor,
    DefinitionError,
    ModelCatalog,
    Node,
    Observation,
    Part,
    RequestCount,
    Stop,
    model_config,
    read_models,
)

K = "x" * 4000  # 1,000 tokens


def bill(input: int, output: int, cached: int | None = None, text: str = "a" * 4000) -> Reply:
    usage: dict[str, int] = {"input": input, "output": output}
    if cached is not None:
        usage["cached"] = cached
    return Reply([Part.Text(text)], Stop.End, meta=json.dumps({"usage": usage}))


class Probe:
    """An extension that counts the walk when told and keeps the answer."""

    name = "probe"

    def __init__(self, counter: object | None = None) -> None:
        self.counted: list[RequestCount] = []
        self.counter = counter
        self.commands = (self.probe,)

    async def probe(self, cursor: Cursor) -> str:
        """Count this walk."""
        self.counted.append(await cursor.count())
        return "counted"


class Fills:
    """A counter that counts every node it is asked about as 7 tokens, plus or minus one."""

    def __init__(self, also: tuple[int, ...] = ()) -> None:
        self.also = also
        self.jobs: list[CountJob] = []
        self.seen: list[Observation] = []

    def count(self, job: CountJob) -> CounterAnswer:
        self.jobs.append(job)
        asked = (*job.unreported, *self.also)
        return CounterAnswer({i: Count(7, Basis.HEURISTIC, 1) for i in asked})

    def observe(self, observation: Observation) -> None:
        self.seen.append(observation)


def catalog() -> ModelCatalog:
    model = {"model": "a", "provider": FAKE_PROVIDER, "context_window": 1_000_000}
    return read_models(cli={"models": {"a": model}})


async def run(tmp_path: Path, replies: list[Reply], probe: Probe) -> Harness:
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider(replies),
        extensions=[probe],
        catalog=catalog(),
        config=model_config("a"),
    )
    for _ in replies:
        await h.send(K)
        await h.settle()
    return h


def proved_turns() -> list[Reply]:
    """Three turns of 1,000-token messages; each request reads the whole previous one."""
    return [bill(1000, 1000), bill(3000, 1000, 1000), bill(5000, 1000, 3000)]


@scenario
async def test_with_no_report_every_node_is_a_ceiling_of_its_bytes(tmp_path: Path) -> None:
    probe = Probe()
    h = await Harness.create(
        tmp_path, provider=FakeProvider([Reply([Part.Text("hi")])]), extensions=[probe]
    )
    await h.send("hello")
    await h.settle()
    await h.run("probe")
    (counted,) = probe.counted
    assert counted.base_nodes == 0
    assert counted.nodes == {
        2: Count(0, Basis.CEILING, len("sys") + 16),
        3: Count(0, Basis.CEILING, len("hello") + 16),
        4: Count(0, Basis.CEILING, len("hi") + 16),
    }
    assert counted.total == Count(0, Basis.CEILING, 3 + 5 + 2 + 3 * 16)
    await h.close()


@scenario
async def test_reports_give_the_total_the_base_and_a_lump_for_each_proved_span(
    tmp_path: Path,
) -> None:
    probe = Probe()
    h = await run(tmp_path, proved_turns(), probe)
    await h.run("probe")
    (counted,) = probe.counted
    assert counted.total == Count(6000, Basis.REPORTED)
    assert counted.base == Count(1000, Basis.HEURISTIC), "a run of one character takes nothing out"
    assert counted.base_nodes == 4, "the root, its config, the system text and the first message"
    # nodes: 0 root, 1 config, 2 system, 3 user, 4 reply, 5 user, 6 reply, 7 user, 8 reply
    assert counted.nodes[4] == Count(2000, Basis.REPORTED), "the reply and the next input"
    assert 5 not in counted.nodes, "inside a lump a node has no count of its own"
    assert counted.nodes[6] == Count(2000, Basis.REPORTED)
    assert 7 not in counted.nodes
    assert counted.nodes[8] == Count(1000, Basis.REPORTED), "the newest reply: its output"
    assert counted.nodes[3].basis is Basis.CEILING, "the base holds it; its bytes cap it"
    assert counted.nodes[3].upper == 4000 + 16
    await h.close()


@scenario
async def test_a_span_the_second_request_does_not_prove_is_a_ceiling(tmp_path: Path) -> None:
    probe = Probe()
    replies = [bill(1000, 1000), bill(3000, 1000, 512), bill(5000, 1000, 3000)]
    h = await run(tmp_path, replies, probe)
    await h.run("probe")
    (counted,) = probe.counted
    assert counted.nodes[4] == Count(1000, Basis.REPORTED), "the reply's own output"
    assert counted.nodes[5] == Count(0, Basis.CEILING, 4000 + 16)
    assert counted.nodes[6] == Count(2000, Basis.REPORTED), "the next span is proved"
    assert counted.total == Count(6000, Basis.REPORTED), "the total is still the bill"
    await h.close()


@scenario
async def test_what_follows_the_newest_report_is_added_as_a_ceiling(tmp_path: Path) -> None:
    probe = Probe()
    call = Reply(
        [Part.Call("c", "big", "{}")],
        Stop.Tools,
        meta=json.dumps({"usage": {"input": 1000, "output": 100}}),
    )
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([call, Fail("the server fell over")]),
        tools=[FakeTool("big", "r" * 400)],
        extensions=[probe],
    )
    await h.send("go")
    await h.settle()
    await h.run("probe")
    (counted,) = probe.counted
    assert counted.total == Count(1100, Basis.CEILING, 1 + 400 + 16), "the bill, and the result"
    await h.close()


@scenario
async def test_a_copy_that_holds_a_whole_lump_takes_its_originals_count(tmp_path: Path) -> None:
    probe = Probe()
    options = {"extensions": {"compaction": {"reserve": 2000, "soft": 5500, "keep": 3000}}}
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([*proved_turns(), bill(2000, 300, text="s" * 800)]),
        extensions=[Compaction(), shipped("usage"), probe],
        catalog=read_models(
            cli={
                "models": {
                    "a": {"model": "a", "provider": FAKE_PROVIDER, "context_window": 40_000}
                },
                **options,
            }
        ),
        config=model_config("a"),
    )
    for _ in range(3):
        await h.send(K)
        await h.settle()
    line = h.session.tree.walk(h.session.cursor(h.cursor).at)
    assert [n.copied_from is not None for n in line] == [
        False,
        False,
        False,
        False,
        True,
        True,
        True,
        False,
    ]
    assert isinstance(line[-1].body, Body.Custom), "the line ends in its undo marker (D33)"
    await h.run("probe")
    (counted,) = probe.counted
    copies = [n for n in line if n.copied_from is not None]
    assert counted.nodes[copies[0].id] == Count(2000, Basis.REPORTED)
    assert copies[1].id not in counted.nodes, "the lump is whole, so its second node is inside it"
    assert counted.nodes[copies[2].id] == Count(1000, Basis.REPORTED)
    await h.close()


@scenario
async def test_a_counter_fills_what_no_report_covers_and_may_not_count_a_reported_node(
    tmp_path: Path,
) -> None:
    counter = Fills()
    probe = Probe(counter)
    h = await run(tmp_path, proved_turns(), probe)
    assert probe.counter is counter
    await h.run("probe")
    (counted,) = probe.counted
    (job,) = counter.jobs
    assert set(job.unreported) == {2, 3}, "the system text and the first message"
    assert set(job.known) == {4, 6, 8}
    assert counted.nodes[3] == Count(7, Basis.HEURISTIC, 1)
    assert counted.nodes[4] == Count(2000, Basis.REPORTED), "a report is never replaced"
    assert counted.total == Count(6000, Basis.REPORTED), "nothing is after the newest report"
    await h.settle()
    counter.also = (4,)  # the counter now also counts reply 4, which a report covers
    with pytest.raises(CommandFailed, match=r"probe.*counted node 4"):
        await h.run("probe")
    await h.close()


@scenario
async def test_usage_says_how_counts_are_made(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, extensions=[shipped("usage")])
    out = await h.run("usage")
    assert out is not None
    assert (
        out.splitlines()[-1] == "counts: reported only, with byte ceilings for what is not sent yet"
    )
    await h.close()
    h = await Harness.create(tmp_path / "b", extensions=[shipped("usage"), Probe(Fills())])
    out = await h.run("usage")
    assert out is not None
    assert out.splitlines()[-1] == (
        "counts: reported, and by the probe extension for what is not sent yet"
    )
    await h.close()


@scenario
async def test_two_extensions_offering_a_counter_are_refused(tmp_path: Path) -> None:
    class Other(Probe):
        name = "other"

    with pytest.raises(
        DefinitionError, match="two extensions offer a counter: 'probe' and 'other'"
    ):
        await Harness.create(tmp_path, extensions=[Probe(Fills()), Other(Fills())])


@scenario
async def test_a_counter_without_a_count_method_is_refused(tmp_path: Path) -> None:
    with pytest.raises(DefinitionError, match="`counter` must have a callable `count"):
        await Harness.create(tmp_path, extensions=[Probe(object())])


# The sum rule (D26 section 1), as a property over random counts.

PROVENANCES = list(Basis)


def random_count(rng: random.Random) -> Count:
    return Count(rng.randrange(0, 5000), rng.choice(PROVENANCES), rng.randrange(0, 300))


def test_a_sum_adds_tokens_and_bounds_and_is_as_weak_as_its_weakest_part() -> None:
    rng = random.Random(26)
    for _ in range(500):
        parts = [random_count(rng) for _ in range(rng.randrange(1, 8))]
        total = parts[0]
        for part in parts[1:]:
            total = total + part
        assert total.tokens == sum(p.tokens for p in parts)
        assert total.bound == sum(p.bound for p in parts)
        assert total.upper == sum(p.upper for p in parts)
        assert total.basis is max((p.basis for p in parts), key=PROVENANCES.index)


def test_a_sum_is_the_same_in_any_order() -> None:
    rng = random.Random(27)
    for _ in range(200):
        parts = [random_count(rng) for _ in range(5)]
        shuffled = rng.sample(parts, len(parts))
        a, b = parts[0], shuffled[0]
        for x, y in zip(parts[1:], shuffled[1:], strict=True):
            a, b = a + x, b + y
        assert a == b


def test_a_count_is_not_negative() -> None:
    with pytest.raises(ValueError, match="not negative"):
        Count(-1, Basis.REPORTED)


@scenario
async def test_a_line_with_no_report_counts_the_tool_definitions_it_will_send(
    tmp_path: Path,
) -> None:
    probe = Probe()
    tool = FakeTool("big", "r", description="d" * 100)
    h = await Harness.create(tmp_path, provider=FakeProvider([]), tools=[tool], extensions=[probe])
    await h.run("probe")
    (counted,) = probe.counted
    assert counted.base.basis is Basis.CEILING
    assert counted.base.bound >= len("big") + 100, "the name and the description, at least"
    assert counted.total.upper >= counted.base.upper
    await h.close()


@scenario
async def test_a_first_message_of_one_repeated_character_stays_in_the_base(tmp_path: Path) -> None:
    # 32 kB of spaces is a few hundred tokens, and no ratio of bytes to tokens says how few: the
    # whole first bill stays in the base. Ordinary text of the same size comes out at a fifth.
    probe = Probe()
    h = await Harness.create(
        tmp_path / "a",
        provider=FakeProvider([bill(10_000, 100, text="a")]),
        extensions=[probe],
    )
    await h.send(" " * 32_000)
    await h.settle()
    await h.run("probe")
    assert probe.counted[0].base == Count(10_000, Basis.HEURISTIC)
    await h.close()
    prose = Probe()
    h = await Harness.create(
        tmp_path / "b",
        provider=FakeProvider([bill(10_000, 100, text="a")]),
        extensions=[prose],
    )
    await h.send("word " * 6400)
    await h.settle()
    await h.run("probe")
    assert prose.counted[0].base == Count(10_000 - 32_000 // 8, Basis.HEURISTIC)
    await h.close()


@scenario
async def test_the_counter_is_shown_every_reply_that_reports_its_usage(tmp_path: Path) -> None:
    """D26 section 4: the driver's `observe` call, after each reply with usage: the reply's
    walk, usage and markers, the digest of its request's tool set, and the span it proved."""
    counter = Fills()
    served = {
        "model": "a-2026",
        "system_fingerprint": "fp1",
        "server": {"build_info": "b7", "n_ctx": 9},
    }
    usage = {"input": 5000, "output": 1000, "cached": 3000}
    marked = Reply([Part.Text("a" * 4000)], Stop.End, meta=json.dumps({"usage": usage, **served}))
    replies = [*proved_turns()[:2], marked, Reply([Part.Text("quiet")])]
    h = await run(tmp_path, replies, Probe(counter))
    first, second, third = counter.seen  # the fourth reply reported no usage: not shown
    assert (first.kind, first.model, first.resolved.model) == ("reply", "a", "a")
    assert first.walk == (0, 1, 2, 3, 4)
    assert first.usage == {"input": 1000, "output": 1000}
    assert first.span is None, "the first reply has no request before it"
    assert first.markers == {}
    assert first.time == h.session.tree.node(4).time
    assert second.span is not None
    assert ([n.id for n in second.span.nodes], second.span.cost) == ([4, 5], 2000)
    assert third.span is not None
    assert ([n.id for n in third.span.nodes], third.span.proof) == ([6, 7], "cache")
    assert third.markers == {"model": "a-2026", "system_fingerprint": "fp1", "build_info": "b7"}
    assert len(first.tools) == 16
    assert first.tools == second.tools == third.tools, "one tool set, one digest"
    await h.close()


@scenario
async def test_a_counter_that_fails_to_observe_is_told_and_costs_no_step(tmp_path: Path) -> None:
    class Broken(Fills):
        def observe(self, observation: Observation) -> None:
            raise RuntimeError("boom")

    h = await run(tmp_path, proved_turns(), Probe(Broken()))
    said = [n for n in h.notices() if "could not observe" in n]
    assert said == ["extension 'probe' could not observe a reply: RuntimeError: boom"] * 3
    assert len(h.provider.requests) == 3, "every turn was sampled"
    assert (await h.view()).hook_error is None
    await h.close()


class Rewrites:
    """An extension whose `rewrite` hangs `lines` new lines under the system text, each a copy of
    the last one's turns in runs of two, every run after a node of its own: as prune leaves a
    line (a stub, then what it kept), over and over. It counts the newest line's walk."""

    name = "rewrites"

    def __init__(self) -> None:
        self.counted: list[RequestCount] = []
        self.cpu: list[float] = []  # the process's CPU seconds each count took, as `counted`
        self.tip = 0
        self.grown: list[Node] = []
        self.commands = (self.grow, self.rewrite, self.recount)

    async def grow(self, cursor: Cursor, turns: int) -> str:
        """Append `turns` turns (a user node and a reply) to the line, no model asked."""
        at = self.grown[-1].id if self.grown else 1
        for _ in range(turns):
            at = cursor.append(at, Body.User(text=f"question {len(self.grown)}"))
            self.grown.append(cursor.node(at))
            at = cursor.append(
                at, Body.Assistant([Part.Text(f"answer {len(self.grown)}")], Stop.End)
            )
            self.grown.append(cursor.node(at))
        return "grown"

    async def recount(self, cursor: Cursor, times: int) -> str:
        """Count the newest line's walk again, `times` over."""
        for _ in range(times):
            await self.count(cursor, self.tip)
        return "counted"

    async def count(self, cursor: Cursor, at: int) -> None:
        began = time.process_time()
        self.counted.append(await cursor.count(at))
        self.cpu.append(time.process_time() - began)

    async def rewrite(self, cursor: Cursor, lines: int) -> str:
        """Write the lines and count the newest."""
        kept = [
            n for n in self.grown or cursor.walk() if isinstance(n.body, Body.User | Body.Assistant)
        ]
        at = 1
        for _ in range(lines):
            at, line = 1, []
            for i in range(0, len(kept), 2):
                at = cursor.append(at, Body.User(text="[pruned]"))
                for node in kept[i : i + 2]:
                    at = cursor.append(at, node.body, copied_from=node.id)
                    line.append(cursor.node(at))
                await asyncio.sleep(0)  # the client is told of each node: let it keep up
            kept = line
        self.tip = at
        await self.count(cursor, at)
        return "rewritten"


@pytest.mark.timeout(60)  # the scenario's own bound: the meter holds the loop, so asyncio's cannot
@pytest.mark.parametrize(
    ("turns", "lines"),
    [
        pytest.param(4, 3, id="shallow"),
        # The stall itself: slow by design, so it runs before a tag.
        pytest.param(16, 20, id="deep", marks=pytest.mark.release),
    ],
)
@scenario
async def test_a_copy_of_a_copy_many_lines_deep_takes_its_originals_count(
    tmp_path: Path, turns: int, lines: int
) -> None:
    """Each copy is counted from its original's walk, and that walk's copies from theirs: one
    measure reads every line back to the one that reported. Each walk is measured once in it,
    so twenty lines of sixteen runs each cost twenty times sixteen walks, not sixteen to the
    twentieth. A session with a dozen prunes and compactions had stalled every step for minutes."""
    rewrites = Rewrites()
    replies = [bill(1000 + 2000 * i, 100 + i) for i in range(turns)]
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider(replies),
        extensions=[rewrites],
        catalog=catalog(),
        config=model_config("a"),
    )
    for _ in replies:
        await h.send(K)
        await h.settle()
    await h.run("rewrite", {"lines": lines})
    (counted,) = rewrites.counted
    line = h.session.tree.walk(rewrites.tip)
    replies_copied = [n for n in line if isinstance(n.body, Body.Assistant)]
    assert len(replies_copied) == turns
    assert all(n.copied_from is not None for n in replies_copied)
    assert [counted.nodes[n.id] for n in replies_copied] == [
        Count(100 + i, Basis.REPORTED) for i in range(turns)
    ]
    await h.close()


@scenario
async def test_a_walk_counted_again_gives_the_same_count_which_a_caller_cannot_change(
    tmp_path: Path,
) -> None:
    """The kept count, on a line small enough for every build; the CPU-time test below shows it
    is kept rather than measured again."""
    rewrites = Rewrites()
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([]),
        extensions=[rewrites],
        catalog=catalog(),
        config=model_config("a"),
    )
    await h.run("grow", {"turns": 5})
    await h.settle()
    await h.run("rewrite", {"lines": 1})
    await h.settle()
    first, *_ = rewrites.counted
    await h.run("recount", {"times": 2})
    await h.settle()
    again = rewrites.counted[1:]
    assert len(again) == 2
    assert all(c == first for c in again), "the same walk, the same count"
    assert len(first.nodes) > 10
    first.nodes.pop(next(iter(first.nodes)))  # type: ignore[attr-defined]
    await h.run("recount", {"times": 1})
    assert rewrites.counted[-1] == again[0], "a caller's change reached nothing the meter kept"
    await h.close()


@pytest.mark.release  # 800 nodes counted 41 times, judged by CPU time: a performance test
@scenario
async def test_the_same_walk_asked_again_is_not_measured_again(tmp_path: Path) -> None:
    """A line pruned into many runs of copies, with no report since, was measured whole on every
    count: compaction counts the line it wrote, and each hook counts the same tip. The walk to
    a node never changes, so what it measured to is kept, and a caller cannot change it."""
    rewrites = Rewrites()
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([]),
        extensions=[rewrites],
        catalog=catalog(),
        config=model_config("a"),
    )
    for _ in range(8):  # a client is told of each node: a few at a time, so it keeps up
        await h.run("grow", {"turns": 50})
        await h.settle()
    await h.run("rewrite", {"lines": 1})
    await h.settle()
    first, *_ = rewrites.counted
    await h.run("recount", {"times": 40})
    await h.settle()
    again = rewrites.counted[1:]
    assert len(again) == 40
    # What the meter reads is private, so its CPU time is the signal: this process's, which other
    # processes' load does not inflate. The first count measures the walk whole; measured whole
    # again, the 40 would cost about 40 of it, and kept they cost about a tenth of one (measured:
    # 0.1 s against 1.5 s). One first count is the line: a wide margin either way.
    assert sum(rewrites.cpu[1:]) < rewrites.cpu[0], "the 40 counts were measured again"
    assert all(c == first for c in again), "the same walk, the same count"
    assert len(first.nodes) > 800
    first.nodes.pop(next(iter(first.nodes)))  # type: ignore[attr-defined]
    await h.run("recount", {"times": 1})
    assert rewrites.counted[-1] == again[0], "a caller's change reached nothing the meter kept"
    await h.close()
