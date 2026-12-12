"""`Router`: the built-in extension, off by default, that chooses the model for a turn from the
text of the input (`tau ext enable router`).

`Options.when` is a list of regexes and `Options.use` the model for each; the first regex that
matches the input (`re.search`) decides. The router writes a `Config` node (`cursor.set_model`)
and a `Custom` node of kind `route` saying why, both before the `User` node, only when the
branch is not on that model already (`cursor.model()`), and tells every client (a model switch
on a branch concerns all of them). `!model text` forces a model and is stripped from the text the
model sees: `model` must be a configured model (`cursor.models()`), else the text goes to the
model as typed. `/route off` (or `/config router enabled=false`) stops the table, not the prefix.
With `once`, the router puts the branch back on the model it was on before it ever routed, after
the turn's last reply: on a line that had none, a `Config` that clears the model (D39).

The table is two lists because the type language has no mapping or pair; their lengths and every
regex are checked when the options are set. With no table it routes nothing but the prefix.
"""

import json
import re
from dataclasses import dataclass
from typing import Annotated, Literal, cast

from tau._config import configured
from tau._core import Author, Body, Draft, Node, Stop
from tau._handles import Cursor, Subject
from tau._value_nodes import cleared_model
from tau._values import Model

PREFIX = re.compile(r"!(\S+)\s+")
KIND = "route"
"""The `kind` of the `Custom` node that says why the router switched: its `data` is
`{"model": ..., "why": ...}`."""


@dataclass(frozen=True)
class Options:
    """`Router`'s options (`/config router`). `when[i]` selects `use[i]`: a table of
    (regex, Model) as two lists, because the type language has no mapping and no pair."""

    # A list option's default is a tuple (a dataclass refuses a list); the value is a list.
    when: Annotated[list[str], "regexes, tried in order against the input"] = ()  # pyright: ignore[reportAssignmentType]
    use: Annotated[list[Model], "the model for each regex in `when`"] = ()  # pyright: ignore[reportAssignmentType]
    enabled: Annotated[bool, "route by the table (the !model prefix always works)"] = True
    once: Annotated[bool, "after the turn's last reply, go back to the model before routing"] = (
        False
    )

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


def model_on(walk: list[Node], skip: Author | None = None) -> str | None:
    """The model the walk's `Config` nodes set last, ignoring those authored by `skip`; `None`
    if none does below the nearest unset one, or below the nearest one that clears the model
    (D39)."""
    for n in reversed(walk):
        if not isinstance(n.body, Body.Config) or n.by == skip:
            continue
        if n.body.config.data is None:
            return None
        data = cast("dict[str, object]", json.loads(n.body.config.data))
        if "model" in data and data["model"] is None:
            return None  # this Config clears the model
        model = data.get("model")
        if model:
            return cast("str", model)
    return None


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

    def _switch(self, cursor: Cursor, model: str, why: str) -> bool:
        """Put the branch on `model` (writes nothing if it is on it); False if it is not a
        configured model. A branch with none configured (D39) is put on it."""
        if model not in cursor.models():
            return False
        if configured(cursor.model) != model:
            cursor.set_model(Model(model))
            cursor.write(Body.Custom(KIND, json.dumps({"model": model, "why": why})))
            cursor.tell(f"now on {model} ({why})")  # the notice names the extension
        return True

    async def pre_input(self, cursor: Cursor, subject: Subject) -> str | None:
        """Strip a `!model` prefix and switch to it, else switch by the table."""
        draft = subject.draft
        assert draft is not None
        assert isinstance(draft.body, Body.User)
        text = draft.body.text
        if (prefix := PREFIX.match(text)) and self._switch(cursor, prefix[1], "prefix"):
            subject.draft = Draft(Body.User(text[prefix.end() :]), draft.delivers, draft.by)
        elif (options := cursor.options()).enabled and (hit := options.route(text)):
            self._switch(cursor, hit[1], f"/{hit[0]}/")
        return None

    async def post_reply(self, cursor: Cursor, subject: Subject) -> str | None:
        """With `once`, put the branch back on its own model when the turn's last reply is in."""
        reply = subject.node
        assert reply is not None
        if not cursor.options().once or not isinstance(reply.body, Body.Assistant):
            return None
        if reply.body.stop == Stop.Tools:  # a tool batch is still the same turn
            return None
        home = model_on(cursor.walk(), skip=cursor.by)
        now = configured(cursor.model)
        if home is None and now is not None:  # it had none: only the router's names one
            cursor.write(cleared_model())
        elif home is not None and home != now:
            cursor.set_model(Model(home))
        return None
