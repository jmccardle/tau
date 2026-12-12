"""The built-in extensions: `tau` (D16 section 2) and `session_name` (D18 section 3).

`tau` is `/model`, `/cursor_model` (`/cursor_model none` clears the cursor's own model) and
`/config`'s function, and the `pre_sample` hook that puts a cursor's own config on its line
(D39 section 3).

`/model` and `/config` write a `Config` node on the cursor's branch as a step of the cursor; the
file stays `tau config`'s to edit. `/model` is a command like any other. `/config` takes a
mapping, which the type language has no hint for, so it is not listed: `Commands.configure` runs
`config`.

A `Config` is a value node (`tau._value_nodes`): `/model` and the hook write nothing where the
line already has that config, and stand on an equal `Config` child of the cursor's node if it has
one. A cursor's settings are the `Config` nodes of its configuration branch (the part of its
reference walk below the unset `Config` nearest its end, `tau._parents.configuration_branch`),
merged (D39 section 3). The node placed on its line holds only those settings, and is
placed only when it would change what is in force there, compared kind by kind (`1` is not
`true`).
"""

from collections.abc import Mapping
from pathlib import Path
from typing import ClassVar

from tau._code_hooks import definition_end
from tau._config import model_config
from tau._core import Body
from tau._handles import Cursor, Subject
from tau._options import fold_config, fold_nodes
from tau._parents import values_of
from tau._sessions import read_name, rename_session
from tau._value_nodes import (
    canonical_config,
    cleared_model,
    same_json,
    stand_on_value,
    value_child,
)
from tau._values import Model

NAME = "tau"
SESSION_NAME = "session_name"


PLACE_ORDER = -200
"""The order of the hook that places a cursor's config: before every other `pre_sample` hook
(`GUARD` is -100), since a budget, a count and the compaction limit all read the model of the
line a sample is made from."""


def place_config(cursor: Cursor) -> None:
    """Put the cursor's own settings on its line (D39 section 3), so the sample is made from
    them. Its settings are the `Config` nodes of its configuration branch, folded as a line's are.
    Nothing is written where adding a node that holds them would leave the line's settings as they
    are; else the cursor stands on an equal `Config` child of its node, or on a new one holding
    just its settings."""
    own = fold_nodes(values_of(cursor, cursor.id))
    if own.model is None and not own.extensions:
        return
    body = canonical_config(own.model, own.extensions)
    line = fold_nodes(cursor.walk())
    after = fold_config(line, body.config)
    if after.model != line.model or not same_json(after.extensions, line.extensions):
        stand_on_value(cursor, body)


def hint(command: str, args: Mapping[str, object]) -> str:
    """What to add to the refused arguments `args` of the command qualified `command`: `/model
    none` is told that `/cursor_model none` clears a cursor's model. Else nothing."""
    if command == f"{NAME}:model" and args.get("model") == "none":
        return "; /cursor_model none clears this cursor's own model"
    return ""


async def model(cursor: Cursor, model: Model) -> None:
    """Switch this branch to a configured model.

    Nothing is written where the branch is on it already."""
    cursor.resolved_model(model)
    if fold_nodes(cursor.walk()).model != model:
        stand_on_value(cursor, canonical_config(model, {}))


async def cursor_model(cursor: Cursor, model: Model | None) -> None:
    """Switch this cursor alone to a configured model, wherever it goes: its next sample puts the
    model on the line it stands on. With none (`/cursor_model none`, or no model) it clears the
    cursor's own model instead: it follows its line's model again, and keeps its other settings.

    Nothing is written where its settings already say so."""
    own = fold_nodes(values_of(cursor, cursor.id)).model
    if model is None:
        if own is not None:  # so it has a configuration branch, and its reference ends it
            reference = cursor.cursor(cursor.id).reference
            assert reference is not None
            cursor.set_reference(cursor.id, value_child(cursor, reference, cleared_model()))
        return
    cursor.resolved_model(model)
    if own == model:
        return  # its settings say this already
    under = definition_end(cursor, cursor.id)  # a branch starts with an unset Config if needed
    cursor.set_reference(cursor.id, value_child(cursor, under, canonical_config(model, {})))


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
