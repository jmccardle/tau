"""`Router`: the built-in extension, off by default, that chooses the model for a turn from the
text of the input (`tau ext enable router`).

`Options.when` is a list of regexes and `Options.use` the model for each; the first regex that
matches the input (`re.search`) decides. `!model text` forces a model and is stripped from the
text the model sees: `model` must be a configured model (`cursor.models()`), else the text goes
to the model as typed. `/route off` (or `/config router enabled=false`) stops the table, not the
prefix. A switch tells every client (`now on MODEL (WHY)`).

The router overrides the model where it is decided (proposed 2026-12-12, pending John; D39
section 3), and writes nothing where the model in force there is already the one chosen:

- A cursor that follows its line (its settings name no model): a `Config` node
  (`cursor.set_model`, so an equal `Config` child is stood on: two routes to one model from one
  node share it, each with its own `route` node under it) and a `Custom` node of kind `route` on
  the line, both before the `User` node. The route belongs to that line.
- A cursor with a model of its own (`/cursor_model`): the model is appended to its configuration
  branch under its reference, as `/cursor_model` does, and the `route` node after it there, and
  the reference moves. D39 section 3 places it on the line before the sample. The route follows
  the cursor wherever it is moved. That `route` node is a mark of one event in the configuration
  branch, as `job_called` is: no reader of values reads it.

The `route` node's data is `{"model", "why", "was", "on"}`: the model chosen, why (`/REGEX/` or
`prefix`), what it replaced (the model in force at that level, or `null` for none), and the level
(`"line"` or `"cursor"`).

With `once`, after the turn's last reply, the router reads its newest `route` node, on the line
and on the cursor's configuration branch, and puts back what it says at its level: on the line,
the model it replaced, or a `Config` that clears the model where there was none (D39); on the
cursor, the model it replaced, appended under the reference (the reference is not moved back:
a hook may have appended to it during the turn). It puts back only what the router changed: only
while the `Config` that route wrote is still the one deciding the model at its level. Anything
written since that names or clears the model (a `/model`, a `/cursor_model`, the putting back
itself) means there is nothing to put back. A `route` node written before routes recorded `was`
records nothing to put back, and `once` does nothing for it.

The table is two lists because the type language has no mapping or pair; their lengths and every
regex are checked when the options are set. With no table it routes nothing but the prefix.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Literal, cast

from tau._builtin import cursor_model
from tau._code_hooks import extend
from tau._config import config_fields, configured
from tau._core import Body, Draft, Node, Stop
from tau._handles import Cursor, Subject
from tau._options import fold_nodes
from tau._parents import values_of
from tau._value_nodes import cleared_model, stand_on_settings
from tau._values import Model

PREFIX = re.compile(r"!(\S+)\s+")
KIND = "route"
"""The `kind` of the `Custom` node that says why the router switched and what it replaced: its
`data` is `{"model", "why", "was", "on"}` (the module docstring)."""
LINE = "line"
"""`on` of a route written on the line, before the `User` node."""
CURSOR = "cursor"
"""`on` of a route written on the cursor's configuration branch, under its reference."""


@dataclass(frozen=True)
class Options:
    """`Router`'s options (`/config router`). `when[i]` selects `use[i]`: a table of
    (regex, Model) as two lists, because the type language has no mapping and no pair."""

    # A list option's default is a tuple (a dataclass refuses a list); the value is a list.
    when: Annotated[list[str], "regexes, tried in order against the input"] = ()  # pyright: ignore[reportAssignmentType]
    use: Annotated[list[Model], "the model for each regex in `when`"] = ()  # pyright: ignore[reportAssignmentType]
    enabled: Annotated[bool, "route by the table (the !model prefix always works)"] = True
    once: Annotated[
        bool, "after the turn's last reply, put back the model the route replaced, where it was"
    ] = False

    def __post_init__(self) -> None:
        if len(self.when) != len(self.use):
            raise ValueError("`when` and `use` must be the same length")
        for pattern in self.when:
            try:
                re.compile(pattern)
            except re.error as e:
                raise ValueError(f"pattern {pattern!r}: {e}") from e

    def route(self, text: str) -> tuple[str, Model] | None:
        """The first regex that matches `text`, and its model."""
        return next(
            ((w, m) for w, m in zip(self.when, self.use, strict=True) if re.search(w, text)),
            None,
        )


def deciding(walk: Sequence[Node]) -> int | None:
    """The `Config` node that decides the model at the end of `walk`: the last one that names a
    model or clears it, below the nearest unset one; `None` where there is none."""
    for n in reversed(walk):
        if not isinstance(n.body, Body.Config):
            continue
        if n.body.config.data is None:
            return None
        fields = config_fields(n.body.config)
        if fields.clears_model or fields.model is not None:
            return n.id
    return None


def newest_route(walk: Sequence[Node]) -> Node | None:
    """The last `route` node on `walk`; `None` if there is none."""
    return next(
        (n for n in reversed(walk) if isinstance(n.body, Body.Custom) and n.body.kind == KIND),
        None,
    )


def to_put_back(cursor: Cursor) -> tuple[str | None, str] | None:
    """What `once` puts back, and at which level (`LINE` or `CURSOR`): what the newest `route`
    node, on the line or on the cursor's configuration branch, says it replaced, while the
    `Config` it wrote still decides the model at its level. `None` if there is no route, if it
    records nothing (a session written before routes did), or if something else has set the
    model there since, putting it back included."""
    walks = (cursor.walk(), values_of(cursor, cursor.id))
    found = [(r, w) for w in walks if (r := newest_route(w)) is not None]
    if not found:
        return None
    node, walk = max(found, key=lambda pair: pair[0].id)
    assert isinstance(node.body, Body.Custom)
    data = cast("dict[str, object]", json.loads(node.body.data))
    if "was" not in data or deciding(walk) != node.parent:
        return None
    return cast("str | None", data["was"]), cast("str", data["on"])


class Router:
    """The built-in extension `router` (the module docstring)."""

    name = "router"
    options = Options

    def __init__(self) -> None:
        self.commands = (self.route,)

    async def route(self, cursor: Cursor, mode: Literal["on", "off"]) -> str:
        """Turn the router's table on or off on this branch."""
        cursor.set_options(enabled=mode == "on")
        return f"routing {mode}"

    async def _switch(self, cursor: Cursor, model: str, why: str) -> bool:
        """Put the cursor on `model` where its model is decided: its configuration branch if it
        has a model of its own (as `/cursor_model` does), else its line (as `/model` does), with
        a `route` node after the `Config` saying what it replaced. Writes nothing if it is on
        `model` already; False if `model` is not a configured one."""
        if model not in cursor.models():
            return False
        own = fold_nodes(values_of(cursor, cursor.id)).model
        was, on = (own, CURSOR) if own is not None else (configured(cursor.model), LINE)
        if was == model:
            return True
        mark = Body.Custom(KIND, json.dumps({"model": model, "why": why, "was": was, "on": on}))
        if on == CURSOR:
            await cursor_model(cursor, Model(model))
            extend(cursor, cursor.id, mark, value=False)  # a mark of one event, not a value
        else:
            cursor.set_model(Model(model))
            cursor.write(mark)
        cursor.tell(f"now on {model} ({why})")  # the notice names the extension
        return True

    async def pre_input(self, cursor: Cursor, subject: Subject) -> str | None:
        """Strip a `!model` prefix and switch to it, else switch by the table."""
        draft = subject.draft
        assert draft is not None
        assert isinstance(draft.body, Body.User)
        text = draft.body.text
        if (prefix := PREFIX.match(text)) and await self._switch(cursor, prefix[1], "prefix"):
            subject.draft = Draft(Body.User(text[prefix.end() :]), draft.delivers, draft.by)
        elif (options := cursor.options()).enabled and (hit := options.route(text)):
            await self._switch(cursor, hit[1], f"/{hit[0]}/")
        return None

    async def post_reply(self, cursor: Cursor, subject: Subject) -> str | None:
        """With `once`, put the branch back on its own model when the turn's last reply is in."""
        reply = subject.node
        assert reply is not None
        if not cursor.options().once or not isinstance(reply.body, Body.Assistant):
            return None
        if reply.body.stop == Stop.Tools:  # a tool batch is still the same turn
            return None
        back = to_put_back(cursor)
        if back is None:
            return None
        was, on = back
        if on == CURSOR:  # it was the cursor's own model: §3 places it at its next sample
            await cursor_model(cursor, Model(cast("str", was)))
        elif was is None:  # the line had no model
            stand_on_settings(cursor, cleared_model())
        else:
            cursor.set_model(Model(was))
        return None
