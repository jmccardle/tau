"""A value is written once under a node (D39 section 1, "Settings are values").

A `Config` node, an unset one, and a `Custom` node an extension says is a value hold a setting
and not an event: writing one under a node that already has an equal child writes nothing and
gives that child. `value_child` is that for a tree handle, `stand_on_value` for a hook's own
cursor, and `equal_child` the lookup both make (a line rewrite makes it for its leading settings,
`tau._lines`). `stand_on_settings` is D39's rule for a `Config` a cursor writes on its line
(`Cursor.set_model`, `Cursor.set_options`, `/model`, `/config`, the router, the hook that places a
cursor's own config): nothing where the settings in force already say it, else `stand_on_value`.

Equal: the same kind of body. `Config`: the same settings as parsed JSON, so key order and
whitespace do not matter, a number is not a `true` and an integer is not a float (`same_json`),
and an unset one equals only an unset one. `Custom`: the same `kind`
and data that is equal as parsed JSON when both parse, else the same text. Text that does not
parse is equal only to the same text, in both.
"""

import json
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, cast

from tau._core import Body, Config, Tree
from tau._options import fold_config, fold_nodes

if TYPE_CHECKING:  # the handles write settings through us, so they import us
    from tau._handles import Cursor, TreeHandle


def canonical_config(
    model: str | None, extensions: Mapping[str, Mapping[str, object]]
) -> Body.Config:
    """The `Config` body that sets `model` and the options in `extensions`, and nothing else, as
    canonical text: keys sorted at every level, compact separators. Equal settings are then equal
    text. An extension with no options in `extensions` sets nothing and is left out. (`model_config`
    writes the same settings with the default separators.)"""
    fields: dict[str, object] = {}
    if model is not None:
        fields["model"] = model
    if set_here := {name: options for name, options in extensions.items() if options}:
        fields["extensions"] = set_here
    return Body.Config(Config(json.dumps(fields, sort_keys=True, separators=(",", ":"))))


def cleared_model() -> Body.Config:
    """The `Config` body that clears the model (`tau._config.config_fields`) and sets nothing
    else, as canonical text: `{"model":null}`."""
    return Body.Config(Config(json.dumps({"model": None}, separators=(",", ":"))))


def _json(text: str) -> tuple[bool, object]:
    try:
        return True, json.loads(text)
    except ValueError:
        return False, None


def _shape(value: object) -> str:
    """`map`, `seq` or `scalar`: what `same_json` compares `value` as."""
    if isinstance(value, Mapping):
        return "map"
    return "seq" if isinstance(value, list | tuple) else "scalar"


def same_json(a: object, b: object) -> bool:
    """Whether the parsed JSON values `a` and `b` are equal, kind by kind: `true`, `1` and `1.0`
    are three different values (Python's `==` would join them), mappings are equal whatever
    their key order, lists only in the same order."""
    shape = _shape(a)
    if shape != _shape(b):
        return False
    if shape == "map":
        m, n = cast("Mapping[object, object]", a), cast("Mapping[object, object]", b)
        return m.keys() == n.keys() and all(same_json(v, n[k]) for k, v in m.items())
    if shape == "seq":
        return _same_items(cast("Sequence[object]", a), cast("Sequence[object]", b))
    return _same_scalar(a, b)


def _same_scalar(a: object, b: object) -> bool:
    return type(a) is type(b) and a == b


def _same_items(x: Sequence[object], y: Sequence[object]) -> bool:
    return len(x) == len(y) and all(same_json(p, q) for p, q in zip(x, y, strict=True))


def same_text(a: str, b: str) -> bool:
    """Whether `a` and `b` are equal as parsed JSON (`same_json`), or as text when either does
    not parse."""
    (a_ok, a_value), (b_ok, b_value) = _json(a), _json(b)
    return same_json(a_value, b_value) if a_ok and b_ok else a == b


def same_value(a: Body, b: Body) -> bool:
    """Whether the bodies `a` and `b` are equal values (the module docstring); a body that is
    no value is equal to none."""
    match a, b:
        case Body.Config(), Body.Config():
            x, y = a.config.data, b.config.data
            if x is None or y is None:
                return x is None and y is None
            return same_text(x, y)
        case Body.Custom(), Body.Custom():
            return a.kind == b.kind and same_text(a.data, b.data)
        case _:
            return False


def _need_value(body: Body) -> None:
    if not isinstance(body, Body.Config | Body.Custom):
        raise TypeError(f"a value node is a Config or a Custom, not {type(body).__name__}")


def equal_child(tree: Tree, parent: int, body: Body) -> int | None:
    """The first child of `parent` whose body is equal to `body`, or `None`. `NoSuchNode` for a
    `parent` that is not a node, `TypeError` for a `body` that is no value."""
    _need_value(body)
    return next((c for c in tree.children(parent) if same_value(tree.node(c).body, body)), None)


def value_child(handle: "TreeHandle", parent: int, body: Body) -> int:
    """The first child of `parent` whose body is equal to `body`; if there is none, `body`
    appended under `parent` (as `TreeHandle.append` does: no cursor moves). Returns its id.
    `NoSuchNode` for a `parent` that is not a node, `TypeError` for a `body` that is no value."""
    found = equal_child(handle.tree, parent, body)
    return handle.append(parent, body) if found is None else found


def stand_on_value(cursor: "Cursor", body: Body) -> int:
    """Stand `cursor` on a child of its node whose body is equal to `body`: move onto it if there
    is one, else `Cursor.write` `body` (append and move in one record). Returns the id of the
    node it stands on. `TypeError` for a `body` that is no value."""
    found = equal_child(cursor.tree, cursor.cursor(cursor.id).at, body)
    if found is None:
        return cursor.write(body)
    cursor.move(found)
    return found


def stand_on_settings(cursor: "Cursor", body: Body.Config) -> int:
    """Put the settings of `body` (a `Config` that is not unset) in force where `cursor` stands
    (D39 section 3, "/model X"): nothing is written where adding `body` there would leave the
    settings in force as they are (compared kind by kind: `1` is not `true`), so an unrelated
    later setting does not matter; else `stand_on_value`. Returns the id of the node the cursor
    stands on. `ConfigError` for a `body` that is malformed."""
    walk = cursor.walk()
    line = fold_nodes(walk)
    after = fold_config(line, body.config)
    if after.model == line.model and same_json(after.extensions, line.extensions):
        return walk[-1].id
    return stand_on_value(cursor, body)
