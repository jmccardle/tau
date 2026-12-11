"""The built-in extensions: `tau` (D16 section 2) and `session_name` (D18 section 3).

`tau` is `/model`, `/cursor_model` (`/cursor_model none` removes the cursor's own settings) and
`/config`'s function, and the `pre_sample` hook that puts a cursor's own config on its line
(D39 section 3).

`/model` and `/config` write a `Config` node on the cursor's branch as a step of the cursor; the
file stays `tau config`'s to edit. `/model` is a command like any other. `/config` takes a
mapping, which the type language has no hint for, so it is not listed: `Commands.configure` runs
`config`.

A `Config` is a value node (`tau._value_nodes`): `/model` and the hook write nothing where the
line already has that config, and stand on an equal `Config` child of the cursor's node if it has
one. A cursor's settings are the `Config` nodes of its reference walk merged from its nearest
unset one down (D39 section 3). The node placed on its line holds only those settings, and is
placed only when it would change what is in force there, compared kind by kind (`1` is not
`true`).
"""

from collections.abc import Mapping
from pathlib import Path
from typing import ClassVar

from tau._config import model_config
from tau._core import Body, Config
from tau._handles import Cursor, Subject
from tau._options import fold_config, fold_nodes
from tau._sessions import read_name, rename_session
from tau._value_nodes import canonical_config, same_json, stand_on_value, value_child
from tau._values import Model

NAME = "tau"
SESSION_NAME = "session_name"


PLACE_ORDER = -200
"""The order of the hook that places a cursor's config: before every other `pre_sample` hook
(`GUARD` is -100), since a budget, a count and the compaction limit all read the model of the
line a sample is made from."""


def place_config(cursor: Cursor) -> None:
    """Put the cursor's own settings on its line (D39 section 3), so the sample is made from
    them. Its settings are the `Config` nodes of its reference walk folded from the nearest unset
    one, as a line's are. Nothing is written where adding a node that holds them would leave the
    line's settings as they are; else the cursor stands on an equal `Config` child of its node,
    or on a new one holding just its settings."""
    own = fold_nodes(cursor.reference_walk(cursor.id))
    if own.model is None and not own.extensions:
        return
    body = canonical_config(own.model, own.extensions)
    line = fold_nodes(cursor.walk())
    after = fold_config(line, body.config)
    if after.model != line.model or not same_json(after.extensions, line.extensions):
        stand_on_value(cursor, body)


async def model(cursor: Cursor, model: Model) -> None:
    """Switch this branch to a configured model.

    Nothing is written where the branch is on it already."""
    cursor.resolved_model(model)
    if fold_nodes(cursor.walk()).model != model:
        stand_on_value(cursor, canonical_config(model, {}))


async def cursor_model(cursor: Cursor, model: Model | None) -> None:
    """Switch this cursor alone to a configured model, wherever it goes: its next sample puts the
    model on the line it stands on. With none (`/cursor_model none`, or no model) it removes the
    cursor's own settings instead: it follows its line again.

    Nothing is written where its settings already say so."""
    state = cursor.cursor(cursor.id)
    reference = state.reference
    if model is None:
        if reference is not None:
            own = fold_nodes(cursor.reference_walk(cursor.id))
            if own.model is not None or own.extensions:
                unset = value_child(cursor, reference, Body.Config(Config(None)))
                cursor.set_reference(cursor.id, unset)
        return
    cursor.resolved_model(model)
    if reference is None:  # a definition starts with an unset Config where the cursor began
        reference = value_child(cursor, state.moves[0].to, Body.Config(Config(None)))
    elif fold_nodes(cursor.reference_walk(cursor.id)).model == model:
        return  # its settings say this already
    cursor.set_reference(cursor.id, value_child(cursor, reference, canonical_config(model, {})))


async def config(cursor: Cursor, extension: str, values: Mapping[str, object]) -> None:
    """Change an extension's options on this branch."""
    if values:  # no values change nothing, so no node says they did
        cursor.write(Body.Config(model_config(extensions={extension: values})))


class Tau:
    """The built-in extension: `/model`, `/cursor_model`, and the hook that places a cursor's own
    config on its line before it samples."""

    name = NAME
    commands = (model, cursor_model)
    order: ClassVar[Mapping[str, int]] = {"pre_sample": PLACE_ORDER}

    async def pre_sample(self, cursor: Cursor, subject: Subject) -> None:
        """Place the cursor's own config on its line, unless an earlier hook has already answered
        the sample (no model is asked, so no config is needed)."""
        if subject.draft is None:
            place_config(cursor)


class SessionName:
    """The built-in extension that names the session in `directory` (D18): `/name [NAME]` shows
    its name, or sets it; an empty name removes it. The program that starts the session adds it
    after the extensions it loads, so it has no key and `load` does not govern it. A rename takes
    no lease (it replaces `info.json`), so it works while the session runs."""

    name = SESSION_NAME

    def __init__(self, directory: Path) -> None:
        def name(name: str | None = None) -> str:
            """Show this session's name, or set it (an empty name removes it)."""
            if name is None:
                return read_name(directory) or "(no name)"
            rename_session(directory, name)
            return f"named {name.strip()!r}" if name.strip() else "name removed"

        self.commands = (name,)
