"""`Usage`: the built-in extension that shows what the session has spent (D24 section 3).

After each reply it shows the cursor's status line (`CursorView.shown`):

    12.3k in · 96% cached · 812 out · $0.014 · ctx 41% · $1.27 session

`cached` appears when the server reports cache reads, the dollar figures when the reply's model
has a `price`, and `ctx` when it has a `context_window`. A model with no price shows no cost,
never `$0`, and a session total that leaves out replies of an unpriced model ends in `+`.
`/usage` prints one row per model for the whole session, and a total.

Cost is computed when shown, never stored, from the price in the config the session started with
(a corrected price applies from the next start): a reply is priced by
the model its branch was on at that node (`model(at=node)`), so a model changed mid-walk is priced
per reply. Money is `Decimal`: prices are decimal numbers such as 0.30 and 3.75, which a float
cannot hold, and a total of thousands of replies must not drift. Summaries and sub-agents are
counted, since their replies are in the tree. A reply that is a copy (compaction and prune
write copies) is counted once, as its original: `counted` is that rule.

The budget: with `max_usd` set (unset: no limit), once the session's spend (the total above) reaches
it, `pre_input` refuses new input and `pre_sample` halts a tool loop before its next sample, both
with `budget: $X of $Y`. A reply that reported no usage (a finished one, or one an abort
cut) is estimated, never counted as free: its input is what `count` says the request it answered
cost and its output what `count` says its own node costs, both at `upper` (the `counter`
extension's count where there is one, else the byte ceiling), priced at its model. When a later
reply on the same walk reports its usage, the input it holds beyond the nearest earlier reporting
reply's (that one's input and output) is what the nodes between them cost together; it is split
among them in proportion to their estimates, and the estimate of each silent reply becomes its
share. Nothing is edited: the correction is worked out when a reply is read. `/usage` ends a
row's lines with the estimate; the totals leave it out. Only a model with no `price` cannot be
held to a budget: nothing can be estimated, so both hooks refuse naming it.

The cache notice: a reply that read nothing from the cache (`cached` reported as 0, not left
out), with at least 4,096 input tokens, shortly after a reply of the same model, tells every
client once per model. It is about money, so only a model with a `price` gets it.
"""

import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, ClassVar, Literal, cast

from tau._config import ConfigError, ModelConfig, configured
from tau._core import Body, Node, Stop
from tau._counts import Reading, counted, reading, tokens
from tau._handles import Cursor, Subject, TreeHandle
from tau._hook_order import GUARD, OBSERVE

NOTICE_MIN_INPUT = 4096
"""The smallest prompt a cache could be expected to serve (Anthropic caches from 1,024 and
Gemini from about 4,000; below that a miss means nothing)."""
NOTICE_WITHIN_MS = 300_000
"""How soon after the previous reply a cache is still warm, in milliseconds."""
_MILLION = -6  # a price is per million tokens: `scaleb(-6)` is exact


_PRICE_FIELDS = ("input", "output", "cache_read", "cache_write")


def _money(value: object, key: str) -> Decimal:
    """`value` as an exact non-negative `Decimal`. A float is read as the shortest text that
    gives it back (`0.3` is 0.3, not 0.299999...), so a price written in a file is the price."""
    if isinstance(value, bool) or not isinstance(value, Decimal | int | float):
        raise ConfigError(f"usage.price {key!r} must be a number, not {value!r}")
    number = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    if not number.is_finite() or number < 0:
        raise ConfigError(f"usage.price {key!r} must be a number of at least 0, not {value!r}")
    return number


@dataclass(frozen=True)
class Price:
    """What a model costs, in USD per million tokens: `input` (prompt tokens neither read from
    nor written to the cache), `output`, `cache_read` and `cache_write`. All four are required:
    a model that writes no cache repeats its `input` price for `cache_write` (D24 ruling 6).
    `cache_write_1h` is optional: the price of a cache write kept for an hour (a reply's
    `written_1h`), which is `cache_write` when it is not given (D26 section 2).
    Amounts are `Decimal`, so a total of many replies has no float drift. `ConfigError` for a
    number below 0, or one that is not a number."""

    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal
    cache_write_1h: Decimal | None = None

    def __post_init__(self) -> None:
        for key in _PRICE_FIELDS:
            object.__setattr__(self, key, _money(getattr(self, key), key))
        hour = self.cache_write if self.cache_write_1h is None else self.cache_write_1h
        object.__setattr__(self, "cache_write_1h", _money(hour, "cache_write_1h"))

    @classmethod
    def of(cls, fields: object) -> "Price":
        """The price a config's `price` object says. `ConfigError` unless it is an object with
        the four fields, and `cache_write_1h` if it likes, each a number of at least 0."""
        if not isinstance(fields, Mapping):
            raise ConfigError(f"usage.price must be an object, not {type(fields).__name__}")
        given = cast("Mapping[str, object]", fields)
        missing = [k for k in _PRICE_FIELDS if k not in given]
        if missing:
            raise ConfigError(
                f"usage.price is missing {missing}; all of {list(_PRICE_FIELDS)} are "
                "required (USD per million tokens; a model that writes no cache repeats "
                "its input price for cache_write)"
            )
        known = (*_PRICE_FIELDS, "cache_write_1h")
        extra = sorted(str(k) for k in given if k not in known)
        if extra:
            raise ConfigError(f"usage.price has unknown keys {extra}; it holds {known}")
        four = (cast("Decimal", given[k]) for k in _PRICE_FIELDS)
        return cls(*four, cache_write_1h=cast("Decimal | None", given.get("cache_write_1h")))


@dataclass(frozen=True)
class ModelOptions:
    """`Usage`'s section of a model's config (`models.X.usage`, D28 section 7): `price`, an
    object of the four `Price` fields, or absent (the model is not priced)."""

    price: Price | None = None

    def __post_init__(self) -> None:
        if self.price is not None and not isinstance(self.price, Price):  # pyright: ignore[reportUnnecessaryIsInstance]
            object.__setattr__(self, "price", Price.of(self.price))


@dataclass(frozen=True)
class Options:
    """`Usage`'s options (`extensions.usage`; `/config usage`)."""

    cache_notice: Annotated[bool, "tell the clients when a reply read nothing from the cache"] = (
        True
    )
    max_usd: Annotated[
        float | None,
        "stop at this much spend in dollars: refuse new input and halt a tool loop (unset: no "
        "limit; every model in use then needs a price)",
    ] = None

    def __post_init__(self) -> None:
        if self.max_usd is not None and not (math.isfinite(self.max_usd) and self.max_usd >= 0):
            raise ValueError(f"max_usd is an amount of dollars, at least 0, not {self.max_usd}")


def cost(usage: Reading, price: Price) -> Decimal:
    """USD for one reply: the prompt tokens neither read from nor written to the cache at the
    `input` price, reads at `cache_read`, writes at `cache_write` (those kept for an hour at
    `cache_write_1h`), and the reply at `output`."""
    cached, written, hour = usage.cached or 0, usage.written or 0, usage.written_1h or 0
    fresh = usage.input - cached - written
    assert price.cache_write_1h is not None  # `Price` sets it
    total = (
        fresh * price.input
        + cached * price.cache_read
        + (written - hour) * price.cache_write
        + hour * price.cache_write_1h
        + usage.output * price.output
    )
    return total.scaleb(_MILLION)


def how_counted(counter: str | None) -> str:
    """The line `/usage` ends with: how counts are made before a request is sent."""
    if counter is None:
        return "counts: reported only, with byte ceilings for what is not sent yet"
    return f"counts: reported, and by the {counter} extension for what is not sent yet"


def money(amount: Decimal) -> str:
    """`amount` in dollars, rounded half up: two decimals from `$1` (`$1.27`), three below
    (`$0.014`), `$0` for exactly nothing and `<$0.001` for less than the display holds. An amount
    that rounds up to a dollar is `$1.00`, so the rule never shows `$1.000`."""
    if amount == 0:
        return "$0"
    shown = amount.quantize(Decimal("0.001"), ROUND_HALF_UP)
    if shown >= 1:
        return f"${amount.quantize(Decimal('0.01'), ROUND_HALF_UP)}"
    return f"${shown}" if shown > 0 else "<$0.001"


def percent(part: int, whole: int) -> str:
    """`part` of `whole` as a whole percent, rounded half up."""
    return f"{(200 * part + whole) // (2 * whole)}%"


@dataclass
class _Row:
    """What one model has spent."""

    samples: int = 0
    input: int = 0
    output: int = 0
    written: int = 0
    cached: int = 0
    cached_of: int = 0  # the input of those replies
    silent: int = 0  # replies that reported no usage
    aborted: int = 0  # replies that were aborted, and reported none
    problems: list[str] = field(default_factory=lambda: [])  # why some reported none
    spent: Decimal = Decimal(0)
    estimates: int = 0  # how many replies are estimated
    guessed: Decimal = Decimal(0)  # what the replies that reported none are estimated to cost
    priced: bool = False
    configured: bool = True

    def add(
        self,
        usage: Reading | None,
        price: Price | None,
        problem: str | None,
        guess: tuple[int, int] | None,
        *,
        aborted: bool,
    ) -> None:
        if usage is None:
            if aborted and problem is None:
                self.aborted += 1
            else:
                self.silent += 1
            if problem is not None:
                self.problems.append(problem)
            if price is not None and guess is not None:
                self.estimates += 1
                self.guessed += cost(Reading(guess[0], guess[1], None, None), price)
            return
        self.samples += 1
        self.input += usage.input
        self.output += usage.output
        self.written += usage.written or 0
        if usage.cached is not None:
            self.cached += usage.cached
            self.cached_of += usage.input
        if price is not None:
            self.spent += cost(usage, price)


class Usage:
    """The built-in extension `usage` (the module docstring)."""

    name = "usage"
    model_options = ModelOptions
    order: ClassVar[Mapping[str, int]] = {
        "pre_input": GUARD,
        "pre_sample": GUARD,
        "post_reply": OBSERVE,
    }
    """The budget halts before any edit (D28); the status line shows what happened."""
    options = Options

    def __init__(self) -> None:
        # Per node of the session, once: nodes never change. `None`: no counted reply.
        # (model, its counts, why it has none if its usage could not be read, whether aborted).
        self._replies: dict[int, tuple[str, Reading | None, str | None, bool]] = {}
        self._guess: dict[int, tuple[int, int]] = {}  # reply that reported none -> (input, output)
        self._fixed: dict[int, int] = {}  # such a reply -> its output, as a later reply shows
        self._scanned = 0
        self._told: set[str] = set()
        self._windows: dict[str, int] = {}  # model -> the window its server last reported
        self.commands = (self.usage,)

    async def usage(
        self,
        tree: TreeHandle,
        format: Annotated[
            Literal["text", "json"], "json: the same numbers, for a program"
        ] = "text",
    ) -> str:
        """What this session has spent: one row per model, and a total. `/usage json` answers
        a JSON object instead (`as_json`), for a client that wants the figures, not the table."""
        rows = await self._rows(tree)
        if format == "json":
            return as_json(rows)
        notes = "".join(f"\n{note}" for note in self._window_notes(tree))
        return f"{table(rows)}{notes}\n{how_counted(tree.counter)}"

    def _window_notes(self, tree: TreeHandle) -> list[str]:
        """One line for each model whose server reports a window other than the config's
        `context_window` (llama.cpp's `n_ctx`): the config's is the one tau uses (D24 ruling 9),
        so a difference is said, never applied."""
        notes: list[str] = []
        for model, served in self._windows.items():
            config = _configured(tree, model)
            ours = None if config is None else config.context_window
            if ours != served:
                has = "sets none" if ours is None else f"says {ours}"
                notes.append(
                    f"{model}: the server reports a window of {served} tokens; "
                    f"the config {has} (context_window)"
                )
        return notes

    async def pre_input(self, cursor: Cursor, subject: Subject) -> str | None:
        """Refuse new input once the budget (`max_usd`) is spent."""
        return await self._budget(cursor)

    async def pre_sample(self, cursor: Cursor, subject: Subject) -> str | None:
        """Halt before any further sample once the budget (`max_usd`) is spent. A guard
        (`order` -100, D28): it runs before compaction summarizes and before any hook at a
        higher order that would answer the sample."""
        return await self._budget(cursor)

    async def _budget(self, cursor: Cursor) -> str | None:
        """Why no more may be spent, or `None`: under the budget, or none is set. Where no model
        is configured (D39) only what was spent counts: no sample can be made there."""
        limit = cursor.options().max_usd
        if limit is None:
            return None
        cap = Decimal(repr(limit))
        rows = await self._rows(cursor)
        here = configured(cursor.model)
        unpriced = [
            m for m, r in rows.items() if (r.samples or r.silent or r.aborted) and not r.priced
        ]
        if here is not None and here not in unpriced and not _priced(cursor, here):
            unpriced.append(here)
        if unpriced:
            named = ", ".join(unpriced)
            return f"budget: no price for model {named}, set its price or unset usage.max_usd"
        spent = sum((r.spent + r.guessed for r in rows.values()), Decimal(0))
        return f"budget: {_dollars(spent)} of {_dollars(cap)}" if spent >= cap else None

    async def post_reply(self, cursor: Cursor, subject: Subject) -> str | None:
        """Show the reply's counts on the cursor, and tell the clients if it missed the cache."""
        node = subject.node
        if node is None or not counted(node):
            return None
        model = cursor.model(at=node.id)
        config = _configured(cursor, model)
        usage, problem = _read(node)
        if usage is None and problem is None and _aborted(node):
            cursor.show(f"{model} reply was aborted and reported no usage")
        elif usage is None:
            cursor.show(f"{model} reported no usage" + (f" ({problem})" if problem else ""))
        else:
            cursor.show(await self._line(cursor, model, usage, config))
        if cursor.options().cache_notice and usage is not None:
            self._notice(cursor, node, model, usage)
        return None

    async def _line(
        self, tree: TreeHandle, model: str, usage: Reading, config: ModelConfig | None
    ) -> str:
        parts = [f"{tokens(usage.input)} in"]
        if usage.cached is not None and usage.input:
            parts.append(f"{percent(usage.cached, usage.input)} cached")
        parts.append(f"{tokens(usage.output)} out")
        price = _price(tree, model)
        if price is not None:
            parts.append(money(cost(usage, price)))
        if config is not None and config.context_window is not None:
            parts.append(f"ctx {percent(usage.input + usage.output, config.context_window)}")
        rows = (await self._rows(tree)).values()
        if any(r.priced for r in rows):
            more = "+" if any(not r.priced and r.samples for r in rows) else ""
            parts.append(f"{money(sum((r.spent for r in rows), Decimal(0)))}{more} session")
        return " · ".join(parts)

    def _notice(self, cursor: Cursor, node: Node, model: str, usage: Reading) -> None:
        """The cache notice (the module docstring)."""
        if usage.cached != 0 or usage.input < NOTICE_MIN_INPUT or model in self._told:
            return
        if _price(cursor, model) is None:  # "full price" means nothing without a price
            return
        tree = cursor.tree
        before = [n for n in tree.walk(node.id)[:-1] if isinstance(n.body, Body.Assistant)]
        if not before:
            return
        previous = before[-1]
        if (
            not counted(previous)
            or node.time - previous.time >= NOTICE_WITHIN_MS
            or cursor.model(at=previous.id) != model
        ):
            return
        self._told.add(model)
        cursor.tell(
            f"{model} read nothing from the prompt cache "
            f"({tokens(usage.input)} tokens sent at full price).",
            level="warning",
        )

    async def _scan(self, tree: TreeHandle) -> None:
        """Read the session's nodes not read yet, estimating each reply that reported no usage
        and correcting the estimates before it by a reply that reports."""
        nodes = tree.tree
        for id in range(self._scanned, len(nodes)):
            node = nodes.node(id)
            if counted(node):
                usage, problem = _read(node)
                try:
                    model = tree.model(at=id)
                except ConfigError as e:
                    model, usage, problem = "(no model)", None, f"node {id}: {e}"
                self._replies[id] = (model, usage, problem, _aborted(node))
                served = _served_window(node)
                if served is not None:
                    self._windows[model] = served
                if usage is None:
                    self._guess[id] = await _guess(tree, node)
                else:
                    await self._settle(tree, node, usage)
            self._scanned = id + 1  # a node that cannot be read is not read again

    async def _settle(self, tree: TreeHandle, reply: Node, usage: Reading) -> None:
        """Correct the output of the replies that reported none, from `reply`, which did.

        Its input covers every node on its walk, so what it holds beyond the nearest earlier
        reporting reply `before` (that one's input and output) is what the nodes between them
        cost together. That sum is split among those nodes in proportion to their estimates
        (`Count.upper` of `tree.count`), so the split is right whatever scale the estimates are
        on, and each silent reply takes its share. Without such a reply `before` the input holds
        the system prompt and the tools too, and nothing is corrected."""
        between: list[Node] = []
        for node in reversed(tree.tree.walk(reply.id)[:-1]):
            known = self._replies.get(node.id)
            if known is not None and known[1] is not None:
                before = known[1]
                break
            between.append(node)
        else:
            return
        silent = [n.id for n in between if n.id in self._guess]
        if not silent or reply.parent is None:
            return
        counts = (await tree.count(at=reply.parent)).nodes
        guessed = {n.id: counts[n.id].upper for n in between if n.id in counts}
        whole = sum(guessed.values())
        extra = max(usage.input - before.input - before.output, 0)
        for id in silent:
            if id in guessed and whole:
                self._fixed[id] = extra * guessed[id] // whole

    async def _rows(self, tree: TreeHandle) -> dict[str, _Row]:
        """One row per model, in the order each first replied, priced by the config now."""
        await self._scan(tree)
        rows: dict[str, _Row] = {}
        models: dict[str, tuple[ModelConfig | None, Price | None]] = {}
        for id, (model, usage, problem, aborted) in self._replies.items():
            if model not in models:
                config = _configured(tree, model)
                models[model] = (config, _price(tree, model))
            config, price = models[model]
            row = rows.setdefault(model, _Row())
            row.configured = config is not None
            row.priced = price is not None
            guess = self._guess.get(id)
            if guess is not None and id in self._fixed:
                guess = (guess[0], self._fixed[id])
            row.add(usage, price, problem, guess, aborted=aborted)
        return rows


async def _guess(tree: TreeHandle, reply: Node) -> tuple[int, int]:
    """What a reply that reported no usage probably cost, as tokens `(input, output)`: the
    request it answered (`tree.count` of the walk to its parent) and its own parts (the count of
    its node). Both are `upper`, so a spending limit errs towards having spent: a ceiling where
    nothing counts better, what the `counter` extension (`tokens`) says where there is one."""
    assert reply.parent is not None  # a reply answers something
    asked = (await tree.count(at=reply.parent)).total.upper
    said = (await tree.count(at=reply.id)).nodes[reply.id].upper
    return asked, said


def _served_window(node: Node) -> int | None:
    """The context window the server said it has when it made this reply (`meta.server.n_ctx`,
    from llama.cpp's `/props`), if it said."""
    if not isinstance(node.body, Body.Assistant) or node.body.meta is None:
        return None
    meta: object = json.loads(node.body.meta)
    server = cast("dict[str, object]", meta).get("server") if isinstance(meta, dict) else None
    window = cast("dict[str, object]", server).get("n_ctx") if isinstance(server, dict) else None
    return window if isinstance(window, int) and not isinstance(window, bool) else None


def _aborted(node: Node) -> bool:
    """Whether `node` is a reply that was cut short by an abort."""
    return isinstance(node.body, Body.Assistant) and node.body.stop == Stop.Interrupted


def _read(node: Node) -> tuple[Reading | None, str | None]:
    """A reply's counts, or none and why they could not be read: a past node never fails a step."""
    try:
        return reading(node), None
    except ValueError as e:
        return None, str(e)


def _dollars(amount: Decimal) -> str:
    """`amount` in dollars for the budget line: two decimals (`$0.42`), and more only where two
    would show a nonzero amount as `$0.00` (`$0.003`)."""
    for places in range(2, 12):
        shown = amount.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)
        if shown > 0 or amount == 0:
            return f"${shown}"
    return f"${amount:f}"


def _priced(tree: TreeHandle, model: str) -> bool:
    """Whether `model` has a price in the config now."""
    return _price(tree, model) is not None


def _price(tree: TreeHandle, model: str) -> Price | None:
    """The price of `model` now (`models.X.usage.price`), or `None`: it has none, or the catalog
    no longer has the model. A section that does not fit raises `ConfigError`: the start refused
    it, so only a catalog changed since can (D28 section 7)."""
    if _configured(tree, model) is None:
        return None
    return cast("ModelOptions", tree.model_options(model)).price


def _configured(tree: TreeHandle, model: str) -> ModelConfig | None:
    """The config of `model` now, or `None` if the catalog no longer has it."""
    try:
        return tree.resolved_model(model)
    except ConfigError:
        return None


_HEAD = ("model", "samples", "input", "cached", "written", "output", "cost")


def _cells(name: str, row: _Row, *, priced: bool, more: str = "") -> list[str]:
    cached = percent(row.cached, row.cached_of) if row.cached_of else "-"
    written = tokens(row.written) if row.written else "-"
    return [
        name + ("" if row.configured else " (not in config)"),
        str(row.samples),
        tokens(row.input),
        cached,
        written,
        tokens(row.output),
        money(row.spent) + more if priced else "-",
    ]


def table(every: dict[str, _Row]) -> str:
    """The `/usage` text for `every` model's row: aligned columns for the models that reported
    usage, a total row when there are several, and a line each for the replies that reported
    none and the models whose cost is missing."""
    rows = {name: row for name, row in every.items() if row.samples}
    silent = _silent(every.values())
    if not rows:
        return "no replies yet" + silent
    lines = [_cells(name, row, priced=row.priced) for name, row in rows.items()]
    if len(rows) > 1:
        priced = any(r.priced for r in rows.values())
        more = "+" if any(not r.priced for r in rows.values()) else ""
        lines.append(_cells("total", _total(rows.values()), priced=priced, more=more))
    text = _aligned([list(_HEAD), *lines]) + silent
    unpriced = [name for name, row in rows.items() if not row.priced]
    return text + ("\nno price, so no cost: " + ", ".join(unpriced) if unpriced else "")


def _decimal(amount: Decimal) -> str:
    """`amount` as an exact decimal string, never in scientific notation."""
    return format(amount, "f")


def _json_row(row: _Row, *, model: str | None = None) -> dict[str, object]:
    """One row of `as_json`: `model` (a total row has none), the counts, and `cost` (`None`
    when the model has no price, so it cannot be told from free)."""
    found: dict[str, object] = {} if model is None else {"model": model}
    found |= {
        "configured": row.configured,
        "priced": row.priced,
        "samples": row.samples,
        "input": row.input,
        "output": row.output,
        "cached": row.cached,
        "cached_input": row.cached_of,
        "written": row.written,
        "cost": _decimal(row.spent) if row.priced else None,
        "silent": row.silent,
        "aborted": row.aborted,
        "estimates": row.estimates,
        "estimated_cost": _decimal(row.guessed) if row.estimates else None,
    }
    return found


def as_json(every: dict[str, _Row]) -> str:
    """`/usage json`: `{"models": [row, ...], "total": row, "cost_complete": bool}` as JSON
    text. A row is `{"model", "configured", "priced", "samples", "input", "output", "cached",
    "cached_input", "written", "cost", "silent", "aborted", "estimates", "estimated_cost"}`:
    `samples` counts replies that reported usage, `cached` the tokens read from the prompt cache
    among those that said (`cached_input` is their input, so `cached / cached_input` is the hit
    rate), `cost` and `estimated_cost` decimal strings in dollars (`null`: no price, or nothing
    estimated), and `silent`, `aborted` and `estimates` the replies that reported none. The
    `total` row has no `model`; its `cost` adds the priced models, and `cost_complete` is false
    when a model that replied has no price (the text ends that total in `+`). Every model that
    has replied is a row, in the order each first replied."""
    total = _total(every.values())
    total.silent = sum(r.silent for r in every.values())
    total.aborted = sum(r.aborted for r in every.values())
    total.estimates = sum(r.estimates for r in every.values())
    total.guessed = sum((r.guessed for r in every.values()), Decimal(0))
    total.priced = any(r.priced for r in every.values())
    complete = all(r.priced for r in every.values() if r.samples)
    document = {
        "models": [_json_row(row, model=name) for name, row in every.items()],
        "total": _json_row(total),
        "cost_complete": complete,
    }
    return json.dumps(document)


def _aligned(grid: list[list[str]]) -> str:
    """`grid` as columns, the first left and the rest right aligned."""
    widths = [max(len(r[c]) for r in grid) for c in range(len(_HEAD))]
    return "\n".join(
        "  ".join(
            cell.ljust(w) if c == 0 else cell.rjust(w)
            for c, (cell, w) in enumerate(zip(row, widths, strict=True))
        )
        for row in grid
    )


def _total(rows: Iterable[_Row]) -> _Row:
    """The rows added up."""
    total = _Row()
    for row in rows:
        total.samples += row.samples
        total.input += row.input
        total.output += row.output
        total.written += row.written
        total.cached += row.cached
        total.cached_of += row.cached_of
        total.spent += row.spent
    return total


def _silent(rows: Iterable[_Row]) -> str:
    """The lines for replies that reported no usage, with why where it could not be read, and
    for replies that were aborted before they reported any."""
    rows = list(rows)
    text = ""
    count = sum(row.silent for row in rows)
    if count:
        who = "reply reported" if count == 1 else "replies reported"
        why = [p for row in rows for p in row.problems]
        text += f"\n{count} {who} no usage and not counted" + (
            f" ({'; '.join(why)})" if why else ""
        )
    cut = sum(row.aborted for row in rows)
    if cut:
        who = "reply was" if cut == 1 else "replies were"
        text += f"\n{cut} {who} aborted and reported no usage"
    guessed = sum((row.guessed for row in rows), Decimal(0))
    if guessed:
        n = sum(row.estimates for row in rows)
        who = "reply that reported" if n == 1 else "replies that reported"
        text += (
            f"\n~{money(guessed)} estimated for {n} {who} no usage "
            "(counted toward max_usd, not in the totals above)"
        )
    return text
