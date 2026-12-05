"""The meter (D26 section 4): core's answer to "what will this walk cost?", with no counter.

It reads the reports in the walk and nothing else. The walk to a node is the request that
produced the replies on it, so a reply's reported `input` is the bill for the nodes before it.
For the replies that report (the **reports**, in walk order):

- **The base** is the prefix and the request's overhead (tool definitions, hidden prompts,
  per-message overhead), counted as one: the first report's `input` less the body nodes before
  that reply (the first message; a compacted line's summary and copies). A lump among them comes
  out at its cost; any other node comes out at the lowest its bytes allow
  (`lowest_tokens`), and a base made that way is `HEURISTIC`. With no report the base is
  the ceiling of the tool definitions.
- **A span** is the nodes from one report's reply up to the next report's. Its cost is the
  difference of the two `input`s, and that is exact only if the first request is a prefix of the
  second as the server sees it. It is **proved** in one of three ways (`Span.proof`): `cache`,
  the second reports `cached` equal to the first's `input`, or to the first's `cached` plus
  `written` (the server found the whole first request, up to its last block, in its cache:
  Anthropic); `slot`, llama.cpp's `timings` say the second request read at
  least the whole first request from its slot (`cache_n` of the second is no less than
  `prompt_n + cache_n` of the first); `prefix`, the second reply's `meta.sent.extends` names the
  first reply (the provider found the first request to be a byte prefix of the second when it
  sent it: OpenAI and Gemini). A proved span is one **lump**: its first node holds the cost and
  the others have no count of their own.
- **The newest reply** costs its `output`.
- **Everything else** (nodes after the newest report, nodes in a span that is not proved, every
  node while there is no report) is a **ceiling** (`tau._counts.ceiling_of`).
- **A copy** takes its original's count from the original's own walk, when the copy holds the
  whole lump; so the first request after a compaction is mostly exact.

The total is the newest report's `input` plus its reply's `output`, plus the ceilings of the
nodes after it. With no report the total is the ceilings of the whole walk and of the tool
definitions.
"""

import asyncio
import json
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import cast

from tau._config import ConfigError, ModelConfig
from tau._core import Body, Node
from tau._counts import (
    NONE,
    Basis,
    Count,
    Counter,
    CountJob,
    ImageRule,
    Observation,
    Reading,
    RequestCount,
    Span,
    SpanProof,
    _Described,  # pyright: ignore[reportPrivateUsage]
    ceiling_of,
    counted,
    image_rule,
    image_why,
    lowest_tokens,
    reading,
    reported,
    sent,
    tools_hash,
    wrapped_count,
)
from tau._lines import prefix_length
from tau._values import DefinitionError


@dataclass(frozen=True)
class Measured:
    """A request count and what the meter keeps to answer further questions about it: `anchor`
    (the newest report's `input` and its reply's `output`; `NONE` with no report), `after` (the
    nodes with a count after the newest report, which add to the anchor), `lumps` (the node
    ids each lump of more than one node covers, by its first) and `spans` (the spans the
    walk's own reports prove, oldest first)."""

    request: RequestCount
    anchor: Count
    after: tuple[int, ...]
    lumps: Mapping[int, tuple[int, ...]]
    spans: tuple[Span, ...] = ()


@dataclass(frozen=True)
class _Report:
    """A reply that reports its usage: where it is on the walk, its `usage`, and what else its
    `meta` says that can prove a span: `extends` (`meta.sent.extends`) and `slot` (llama.cpp's
    `timings.prompt_n` and `timings.cache_n`)."""

    at: int
    usage: Reading
    extends: int | None = None
    slot: tuple[int, int] | None = None


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


MARKERS = ("model", "system_fingerprint")
SERVER_MARKERS = ("build_info", "template_sha256", "model_size", "n_params", "n_vocab")


def _markers(meta: Mapping[str, object]) -> dict[str, str]:
    """A reply's drift markers (D26 section 2), by name, each as text: what `meta` says about
    which model and server answered. A window (`n_ctx`) is not one: it changes no count."""
    server = meta.get("server")
    held: Mapping[str, object] = (
        cast("dict[str, object]", server) if isinstance(server, dict) else {}
    )
    found: dict[str, object] = {k: meta.get(k) for k in MARKERS}
    found.update({k: held.get(k) for k in SERVER_MARKERS})
    return {k: str(v) for k, v in found.items() if isinstance(v, str | int) and v != ""}


def _report(at: int, node: Node, usage: Reading) -> _Report:
    assert isinstance(node.body, Body.Assistant)
    assert node.body.meta is not None
    meta = cast("dict[str, object]", json.loads(node.body.meta))
    sent, timings = meta.get("sent"), meta.get("timings")
    extends = cast("dict[str, object]", sent).get("extends") if isinstance(sent, dict) else None
    slot = None
    if isinstance(timings, dict):
        fields = cast("dict[str, object]", timings)
        fresh, read = fields.get("prompt_n"), fields.get("cache_n")
        if _is_count(fresh) and _is_count(read):
            slot = (cast("int", fresh), cast("int", read))
    return _Report(at, usage, cast("int", extends) if _is_count(extends) else None, slot)


def _reports(walk: list[Node]) -> list[_Report]:
    """The replies of `walk` that report their usage, in walk order. A reply whose usage cannot
    be read is a reply with none."""
    found: list[_Report] = []
    for i, node in enumerate(walk):
        if not counted(node):
            continue
        try:
            usage = reading(node)
        except ValueError:
            continue
        if usage is not None:
            found.append(_report(i, node, usage))
    return found


def _base(
    walk: list[Node],
    billed: int,
    first: int,
    nodes: Mapping[int, Count],
    lumps: Mapping[int, tuple[int, ...]],
) -> Count:
    """What the first bill holds besides the prefix: its overhead and the prefix are the base.
    The body nodes before the first reply (the first message, or a compacted line's summary and
    copies) are taken out of the bill: exactly where they make a whole lump (their count is a
    difference of two bills), and otherwise by the lowest their bytes allow
    (`lowest_tokens`), so the base is never less than the prefix and the overhead and
    is a bound on them. A base with a node taken out that way is `HEURISTIC`."""
    out, bounded = 0, False
    for node in walk[prefix_length(walk) : first]:
        count = nodes.get(node.id)
        if count is None:
            continue  # inside a lump, whose first node holds the sum
        if node.id in lumps:
            out += count.tokens
        else:
            out += lowest_tokens(node.body)
            bounded = True
    left = max(billed - out, 0)
    return Count(left, Basis.HEURISTIC if bounded else Basis.REPORTED)


def _read_whole_cache(before: Reading, after: Reading) -> bool:
    """Whether the second request read from the cache exactly what the first had cached:
    everything up to its last breakpoint, which τ puts on the last block. Anthropic bills a few
    tokens after that block (10 on Claude Haiku 4.5 with tools and thinking, recorded), so its
    `cached` never equals the first `input`; the same few close every request, so the
    difference of the two bills is still the span's cost."""
    if before.cached is None or before.written is None or after.cached is None:
        return False
    return after.cached > 0 and after.cached == before.cached + before.written


def _proof(walk: list[Node], first: _Report, second: _Report) -> SpanProof | None:
    """How the span from one report to the next is proved (the module docstring), or `None` if it
    is not. Another reply between them, reporting or not, breaks the chain of requests, and a
    second bill smaller than the first is no span at all."""
    before, after = first.usage, second.usage
    if (
        before.input <= 0
        or after.input < before.input
        or any(counted(walk[k]) for k in range(first.at + 1, second.at))
    ):
        return None
    if after.cached == before.input or _read_whole_cache(before, after):
        return "cache"
    if first.slot is not None and second.slot is not None and second.slot[1] >= sum(first.slot):
        return "slot"
    if second.extends == walk[first.at].id:
        return "prefix"
    return None


_Settled = tuple[dict[int, Count], dict[int, tuple[int, ...]], Count | Span | None]
"""What a report settles of every walk through it (`Meter`): counts by node id, lumps by their
first node, and for the first report the base, for any other the span it proves, if it does."""


KEPT_WALKS = 16
"""How many finished measures a `Meter` keeps (the least recently asked about go first)."""


class Meter:
    """Measures the walk to a node, from `node` (a node by id), counting its images by an
    `ImageRule`.

    What a report settles is kept, by the report and the rule: the counts of the nodes before the
    first report, and of the nodes from one report up to the next (whether that span is proved,
    and every count in it, depend only on the nodes between the two, which never change). So a walk
    is measured again only from its newest report on. The last `KEPT_WALKS` finished measures are
    kept too, by their last node and the rule: a walk is asked about again and again within a step
    (a compaction counts the line it wrote, each hook the same tip), and one with no report since
    its last prune would otherwise be measured whole each time. Within one measure each walk it
    asks about (an original, a summary's source) is measured once. A miss is cheap, since the
    spans are settled per report. `measure` hands out copies, so a caller cannot change what is
    kept. Whether a node reports, and what, is kept by node for the same reason."""

    def __init__(self, node: Callable[[int], Node]) -> None:
        self._node = node
        self._reports: dict[int, _Report | None] = {}
        self._settled: dict[tuple[int, ImageRule], _Settled] = {}
        self._done: OrderedDict[tuple[int, ImageRule], Measured] = OrderedDict()
        self._within: dict[tuple[int, ImageRule], Measured] = {}  # the measure under way

    def walk(self, at: int) -> list[Node]:
        """The nodes from the root to `at`."""
        found: list[Node] = []
        node: Node | None = self._node(at)
        while node is not None:
            found.append(node)
            node = None if node.parent is None else self._node(node.parent)
        found.reverse()
        return found

    def measure(self, at: int, images: ImageRule) -> Measured:
        """The walk to `at` measured, its images counted by `images`."""
        key = (at, images)
        found = self._done.get(key)
        if found is None:
            self._within = {}
            try:
                found = self._measured(at, images)
            finally:
                self._within = {}
            self._done[key] = found
            while len(self._done) > KEPT_WALKS:
                self._done.popitem(last=False)
        else:
            self._done.move_to_end(key)
        request = replace(found.request, nodes=dict(found.request.nodes))
        return replace(found, request=request, lumps=dict(found.lumps))

    def _measured(self, at: int, images: ImageRule) -> Measured:
        key = (at, images)
        found = self._within.get(key)
        if found is None:
            found = self._within[key] = self._measure(self.walk(at), images)
        return found

    def _marks(self, walk: list[Node]) -> list[_Report]:
        """`_reports(walk)`, each node read once for the life of the meter."""
        found: list[_Report] = []
        for i, node in enumerate(walk):
            if node.id not in self._reports:
                read = _reports([node])
                self._reports[node.id] = read[0] if read else None
            mark = self._reports[node.id]
            if mark is not None:
                found.append(replace(mark, at=i))
        return found

    def _measure(self, walk: list[Node], images: ImageRule) -> Measured:
        nodes: dict[int, Count] = {}
        lumps: dict[int, tuple[int, ...]] = {}
        marks = self._marks(walk)
        if not marks:
            self._fill(walk, (0, len(walk)), images, nodes, lumps)
            base, covered = self._carried(walk, images)
            after = tuple(n.id for n in walk[covered:] if n.id in nodes)
            total = base + _sum(nodes[i] for i in after)
            return Measured(RequestCount(total, base, covered, nodes), base, after, lumps)
        first, last = marks[0].at, marks[-1].at
        spans: list[Span] = []
        head_nodes, head_lumps, base = self._settle(walk, None, marks[0], images)
        nodes.update(head_nodes)
        lumps.update(head_lumps)
        for earlier, later in pairwise(marks):
            span_nodes, span_lumps, span = self._settle(walk, earlier, later, images)
            nodes.update(span_nodes)
            lumps.update(span_lumps)
            if isinstance(span, Span):
                spans.append(span)
        newest = marks[-1].usage
        nodes[walk[last].id] = reported(newest.output)
        self._fill(walk, (last + 1, len(walk)), images, nodes, lumps)
        anchor = reported(newest.input) + reported(newest.output)
        after = tuple(n.id for n in walk[last + 1 :] if n.id in nodes)
        total = anchor + _sum(nodes[i] for i in after)
        assert isinstance(base, Count)
        request = RequestCount(total, base, first, nodes)
        return Measured(request, anchor, after, lumps, tuple(spans))

    def _settle(
        self,
        walk: list[Node],
        earlier: _Report | None,
        later: _Report,
        images: ImageRule,
    ) -> _Settled:
        """What `later` settles (`_Settled`), kept: from `earlier`, the report before it on
        `walk`, or from the root when it is the first (`None`)."""
        key = (walk[later.at].id, images)
        kept = self._settled.get(key)
        if kept is not None:
            return kept
        nodes: dict[int, Count] = {}
        lumps: dict[int, tuple[int, ...]] = {}
        settled: Count | Span | None = None
        if earlier is None:
            self._fill(walk, (0, later.at), images, nodes, lumps)
            settled = _base(walk, later.usage.input, later.at, nodes, lumps)
        else:
            i, j = earlier.at, later.at
            proof = _proof(walk, earlier, later)
            if proof is not None:
                ids = tuple(n.id for n in walk[i:j])
                cost = later.usage.input - earlier.usage.input
                nodes[ids[0]] = reported(cost)
                settled = Span(tuple(walk[i:j]), cost, proof)
                if len(ids) > 1:
                    lumps[ids[0]] = ids
            else:
                nodes[walk[i].id] = reported(earlier.usage.output)
                self._fill(walk, (i + 1, j), images, nodes, lumps)
        self._settled[key] = (nodes, lumps, settled)
        return nodes, lumps, settled

    def _fill(
        self,
        walk: list[Node],
        between: tuple[int, int],
        images: ImageRule,
        nodes: dict[int, Count],
        lumps: dict[int, tuple[int, ...]],
    ) -> None:
        """Count the nodes of `walk` `between` two indexes (the first in, the second out) with
        no report: a ceiling for each sent node, or for a copy its original's count."""
        j, hi = between
        while j < hi:
            node = walk[j]
            if node.copied_from is None:
                if sent(node.body):
                    nodes[node.id] = self._derived(node, images)
                j += 1
                continue
            end = j
            while end + 1 < hi and walk[end + 1].copied_from is not None:
                end += 1
            self._inherit(walk[j : end + 1], images, nodes, lumps)
            j = end + 1

    def _carried(self, walk: list[Node], images: ImageRule) -> tuple[Count, int]:
        """The base of a line no reply has reported on yet, and how many nodes it covers: the base
        of the line it was written from (the prefix and the overhead are the same), found through
        the first node derived from another, or `NONE` and 0 if there is none or that line had
        no report either."""
        prefix = prefix_length(walk)
        for node in walk[prefix:]:
            if node.derived_from is not None:
                old = self._measured(node.derived_from, images).request
                return (old.base, prefix) if old.base_nodes else (NONE, 0)
        return NONE, 0

    def _derived(self, node: Node, images: ImageRule) -> Count:
        """The count of a node nothing reports: a ceiling, except a `User` node derived from a
        reply that reported (a summary, derived from the summarizer's reply), which is what
        that reply's words cost without its thinking (`Reading.said`) and the ceiling of its
        wrapper."""
        if node.derived_from is not None and isinstance(node.body, Body.User):
            source = self._node(node.derived_from)
            usage = _usage_of(source)
            if usage is not None:
                return wrapped_count(usage.said, source.body, node.body)
        return ceiling_of(node.body, images)

    def _inherit(
        self,
        run: list[Node],
        images: ImageRule,
        nodes: dict[int, Count],
        lumps: dict[int, tuple[int, ...]],
    ) -> None:
        """Count a run of copies from the walk of the original of its last: a copy holding a
        whole lump takes the lump's count, any other a ceiling."""
        origins = [n.copied_from for n in run]
        last = origins[-1]
        assert last is not None
        original = self._measured(last, images)
        k = 0
        while k < len(run):
            node, origin = run[k], origins[k]
            assert origin is not None
            ids = original.lumps.get(origin)
            if ids is not None and tuple(origins[k : k + len(ids)]) == ids:
                nodes[node.id] = original.request.nodes[origin]
                lumps[node.id] = tuple(n.id for n in run[k : k + len(ids)])
                k += len(ids)
                continue
            if ids is None and origin in original.request.nodes:
                nodes[node.id] = original.request.nodes[origin]
            elif sent(node.body):
                nodes[node.id] = ceiling_of(node.body, images)
            k += 1


def _usage_of(node: Node) -> Reading | None:
    """The usage a counted reply reports, or `None` (not a counted reply, none, unreadable)."""
    if not counted(node):
        return None
    try:
        return reading(node)
    except ValueError:
        return None


def _sum(counts: Iterable[Count]) -> Count:
    total = NONE
    for count in counts:
        total += count
    return total


class Counts:
    """What the driver counts through: the meter, and the counter if an extension offers one.
    `node` reads a node, `model` the model of the branch at a node, `tools` the base offer, and
    `counter` the extension offering the counter, as `(key, counter)`, and `overhead` the ceiling
    of what a request carries besides its nodes (the tool definitions), which a line with no
    report yet has to add itself. `calls` gives the providers by name and the tools of the base
    offer, for a count call (D26 section 8)."""

    def __init__(  # noqa: PLR0913, PLR0917 - one reader for each thing a count needs
        self,
        node: Callable[[int], Node],
        model: Callable[[int], str],
        resolved: Callable[[str], ModelConfig],
        tools: Callable[[], tuple[str, ...]],
        counter: Callable[[], tuple[str, Counter] | None],
        overhead: Callable[[], Count],
        calls: Callable[[], tuple[Mapping[str, object], Sequence[_Described]]] = lambda: ({}, ()),
    ) -> None:
        self._calls = calls
        self._meter = Meter(node)
        self._node = node
        self._overhead = overhead
        self._model = model
        self._resolved = resolved
        self._tools = tools
        self._counter = counter

    @property
    def counter(self) -> str | None:
        """The key of the extension offering the counter, or `None`."""
        found = self._counter()
        return None if found is None else found[0]

    def _with_overhead(self, measured: Measured) -> Measured:
        """`measured`, with the overhead added if no report has billed it yet."""
        if measured.request.base_nodes:
            return measured
        overhead = self._overhead()
        request = replace(measured.request, base=overhead, total=measured.request.total + overhead)
        return replace(measured, request=request, anchor=overhead)

    def images(self, at: int) -> ImageRule:
        """How the model of the branch at `at` counts images (`image_rule`); a model the catalog
        no longer has gets the estimate of a provider tau does not know, which `why` says."""
        try:
            return image_rule(self._resolved(self._model(at)))
        except ConfigError:
            return ImageRule("")

    def spans(self, at: int) -> list[Span]:
        """The proved spans of the walk to `at`, oldest first."""
        return list(self._meter.measure(at, self.images(at)).spans)

    def observation(self, reply: int, tools: str) -> Observation | None:
        """What a counter is shown of the reply at node `reply`, whose request offered the tool
        set `tools` (its digest): `None` for a node that is not a reply that counts, one that
        reported no usage that can be read, or one whose model the catalog no longer has."""
        node = self._node(reply)
        usage = _usage_of(node)
        if usage is None:
            return None
        assert isinstance(node.body, Body.Assistant)
        assert node.body.meta is not None
        meta = cast("dict[str, object]", json.loads(node.body.meta))
        model = self._model(reply)
        try:
            resolved = self._resolved(model)
        except ConfigError:
            return None
        spans = self._meter.measure(reply, image_rule(resolved)).spans
        newest = spans[-1] if spans and spans[-1].nodes[-1].id == node.parent else None
        return Observation(
            "reply",
            model,
            resolved,
            tuple(n.id for n in self._meter.walk(reply)),
            cast("dict[str, int]", meta["usage"]),
            _markers(meta),
            tools,
            newest,
            node.time,
        )

    def observing[T](
        self,
        reply: int,
        tools: str,
        then: Callable[[], Awaitable[T]],
        tell: Callable[[str], None],
    ) -> Callable[[], Awaitable[T]]:
        """`then`, after the counter (if an extension offers one) has observed the reply at node
        `reply` (D26 section 4): the driver's `observe` call, made before the reply's
        `post_reply` hooks. A counter that fails is told to the clients with `tell`; the reply is
        already in the tree, and the step goes on."""

        async def effect() -> T:
            found = self._counter()
            observation = None if found is None else self.observation(reply, tools)
            if found is not None and observation is not None:
                key, counter = found
                try:
                    await asyncio.to_thread(counter.observe, observation)
                except Exception as e:
                    tell(f"extension {key!r} could not observe a reply: {type(e).__name__}: {e}")
            return await then()

        return effect

    async def count(self, at: int) -> RequestCount:
        """The request count of the walk to `at`: the meter's, with a counter's answer for the
        nodes no report covers. `DefinitionError` naming the extension if the counter counts a
        node a report covers or one it was not asked about."""
        images = self.images(at)
        measured = self._with_overhead(self._meter.measure(at, images))
        model = self._model(at)
        request = measured.request
        walk = tuple(self._meter.walk(at))
        why = image_why(walk, request.nodes, images, model)
        found = self._counter()
        if found is None:
            return replace(request, why=why)
        key, counter = found
        unreported = tuple(i for i, c in request.nodes.items() if c.basis is not Basis.REPORTED)
        job = CountJob(
            walk,
            model,
            self._resolved(model),
            self._tools(),
            request.base,
            request.base_nodes,
            {i: c for i, c in request.nodes.items() if c.basis is Basis.REPORTED},
            unreported,
            tools_hash(self._calls()[1]),
        )
        answer = await asyncio.to_thread(counter.count, job)
        stray = [i for i in answer.nodes if i not in unreported]
        if stray:
            raise DefinitionError(
                f"extension {key!r} counted node {stray[0]}, which a report covers or which "
                "is not in the request"
            )
        merged = {**request.nodes, **answer.nodes}
        total = measured.anchor + _sum(merged[i] for i in measured.after)
        if answer.total is not None:
            if answer.total.basis not in {Basis.RENDERED, Basis.CALIBRATED}:
                raise DefinitionError(
                    f"extension {key!r} counted the whole request as {answer.total.basis}: a "
                    "whole-request count must be rendered or calibrated"
                )
            total = answer.total
        said = "; ".join(w for w in (answer.why, why) if w) or None
        return replace(request, total=total, nodes=merged, why=said)

    async def count_call(self, at: int) -> int | None:
        """The server's own count of the request the walk to `at` makes with the base offer's
        tools, from the model's provider's `count_call` (D26 section 8), shown to the counter as
        a `count_call` observation; `None` when the provider has no count endpoint for that
        model. What the provider raises (`SampleError`) propagates; so does what the counter's
        `observe` raises."""
        model = self._model(at)
        resolved = self._resolved(model)
        providers, tools = self._calls()
        call = getattr(providers.get(resolved.provider), "count_call", None)
        if call is None:
            return None
        walk = self._meter.walk(at)
        counted: int | None = await call(walk, resolved, tools)
        if counted is None:
            return None
        found = self._counter()
        if found is not None:
            observation = Observation(
                "count_call",
                model,
                resolved,
                tuple(n.id for n in walk),
                {"input": counted},
                {},
                tools_hash(tools),
                None,
                walk[-1].time,
            )
            await asyncio.to_thread(found[1].observe, observation)
        return counted
