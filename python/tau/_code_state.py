"""What a script leaves for the next one: its definitions and its variables (D35 section 4).

After each `code` call that changed it, the script's namespace is saved in a `Custom` node of
kind `code_state`, hung beside the node that made the call. The next call on that branch starts
from the nearest one in its lineage, so a cursor that goes back, or a second cursor opened
earlier, has the variables of where it stands and never of a future it is not on. A job's line
starts from the state its `job` node recorded when the job took its turn to start
(`started_from`).

A state is two things:

- **definitions**: the source of each top-level `def` and `class` still bound to what it defined,
  run again into the new namespace (a function reads its globals from the namespace it was
  defined in, so a copy would read the old one);
- **variables**: every other name, as one pickle. A function or class the script defined, a tool
  function and a module are saved by name, so an instance of a script's own class is kept. What
  cannot be pickled (a socket, a lock, a generator, a lambda) is not kept, and the call says so:
  a script cannot hold a connection from one call to the next.

Reading a state unpickles it, with only the classes a script's own values are made of allowed
(`_ALLOWED`): a session file from elsewhere cannot name anything else.
"""

import base64
import builtins
import io
import json
import pickle
import types
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NoReturn, cast

from tau._core import Body, Tree
from tau._parents import JOB
from tau._recall import CODE_STATE, lineage

NAMESPACE = "code"
"""A script's `__name__`: the `__module__` of what it defines."""

_PLAIN = (str, bytes, int, float, bool, type(None))
_BUILTIN_TYPES = frozenset(
    name for name, value in vars(builtins).items() if isinstance(value, type)
)
_ALLOWED = frozenset(
    {
        ("collections", "OrderedDict"),
        ("collections", "defaultdict"),
        ("collections", "Counter"),
        ("collections", "deque"),
        ("copyreg", "_reconstructor"),
        ("re", "_compile"),
        (__name__, "Result"),
    }
)


class Result(str):
    """What a tool answered a script: its text, and `node`, the id of the node that logs the
    call. `store` of one is that id; `slots` of it reads the node."""

    __slots__ = ("node",)
    node: int

    def __new__(cls, text: str = "", node: int = -1) -> "Result":
        made = super().__new__(cls, text)
        made.node = node
        return made

    def __reduce__(self) -> tuple[type["Result"], tuple[str, int]]:
        return (Result, (str(self), self.node))


class _Save(pickle.Pickler):
    def __init__(self, file: io.BytesIO, named: Mapping[int, tuple[str, str]]) -> None:
        super().__init__(file, protocol=5)
        self._named = named

    def persistent_id(self, obj: object) -> tuple[str, str] | None:
        return self._named.get(id(obj))


class _Load(pickle.Unpickler):
    def __init__(self, file: io.BytesIO, namespace: Mapping[str, object]) -> None:
        super().__init__(file)
        self._namespace = namespace

    def persistent_load(self, pid: object) -> object:
        _, name = cast("tuple[str, str]", pid)
        if name not in self._namespace:
            raise pickle.UnpicklingError(f"{name} is not defined any more")
        return self._namespace[name]

    def find_class(self, module_name: str, global_name: str) -> Any:
        if module_name == "builtins" and global_name in _BUILTIN_TYPES:
            return getattr(builtins, global_name)
        if (module_name, global_name) in _ALLOWED:
            return super().find_class(module_name, global_name)
        raise pickle.UnpicklingError(f"a value of {module_name}.{global_name} is not kept")


def _dumps(values: Mapping[str, object], named: Mapping[int, tuple[str, str]]) -> bytes:
    out = io.BytesIO()
    _Save(out, named).dump(dict(values))
    return out.getvalue()


def _loads(data: bytes, namespace: Mapping[str, object]) -> dict[str, object]:
    loaded: object = _Load(io.BytesIO(data), namespace).load()
    if not isinstance(loaded, dict):
        raise pickle.UnpicklingError("not a namespace")
    return cast("dict[str, object]", loaded)


def _copied(
    values: Mapping[str, object],
    named: Mapping[int, tuple[str, str]],
    namespace: Mapping[str, object],
) -> bytes:
    """`values` pickled, once they are shown to load again."""
    data = _dumps(values, named)
    _loads(data, namespace)
    return data


@dataclass(frozen=True)
class State:
    """A saved namespace: `definitions` as `(name, source)` in the order to run them, and
    `variables`, the pickle of the rest."""

    definitions: tuple[tuple[str, str], ...] = ()
    variables: bytes = b""

    @property
    def empty(self) -> bool:
        return not self.definitions and not self.variables

    def body(self) -> Body:
        """The `Custom` node that holds it."""
        data = {
            "definitions": [list(d) for d in self.definitions],
            "variables": base64.b64encode(self.variables).decode("ascii"),
        }
        return Body.Custom(CODE_STATE, json.dumps(data))

    @staticmethod
    def of(body: Body) -> "State | None":
        """The state a node with this body holds; `None` for any other body. `ValueError` for a
        `code_state` node whose data is not one."""
        if not isinstance(body, Body.Custom) or body.kind != CODE_STATE:
            return None
        value: object = json.loads(body.data)
        if not isinstance(value, dict):
            raise ValueError("a code_state node's data is a JSON object")
        record = cast("dict[str, object]", value)
        definitions = cast("list[list[str]]", record.get("definitions", []))
        variables = record.get("variables", "")
        if not isinstance(variables, str):
            raise ValueError("a code_state node's variables are base64 text")
        return State(
            tuple((str(name), str(source)) for name, source in definitions),
            base64.b64decode(variables),
        )


def started_from(body: Body) -> tuple[bool, int | None]:
    """Whether `body` is a `job` node's (`tau._jobs`), and the `code_state` node its line's
    scripts start from (`None`: they start empty), which the job recorded when it took its turn to
    start (D35 section 4). `ValueError` for a `job` node whose `state` is neither an id nor
    `null`."""
    if not isinstance(body, Body.Custom) or body.kind != JOB:
        return False, None
    value: object = json.loads(body.data)
    state = cast("dict[str, object]", value).get("state") if isinstance(value, dict) else None
    if state is not None and (not isinstance(state, int) or isinstance(state, bool)):
        raise ValueError("a job node's state is the id of a code_state node, or null")
    return True, state


def latest_node(tree: Tree, at: int) -> int | None:
    """The `code_state` node the nearest `code` call in the lineage of `at` left
    (`tau._recall.lineage`: its walk, then the walks its nodes were made from); `None` if there is
    none. A `job` node on the way ends the search with the state it recorded (`started_from`),
    so a job's script never reads what its starter did after it started."""
    for node in lineage(tree, at):
        job, state = started_from(node.body)
        if job:
            return state
        for child in reversed(tree.children(node.id)):
            if State.of(tree.node(child).body) is not None:
                return child
    return None


def latest(tree: Tree, at: int) -> State | None:
    """The state `latest_node` finds for `at`; `None` if there is none. `ValueError` if a node
    read on the way is malformed."""
    found = latest_node(tree, at)
    return None if found is None else State.of(tree.node(found).body)


def restore(
    state: State, namespace: dict[str, object], defined: dict[str, tuple[str, object]]
) -> list[str]:
    """Put `state` into `namespace`: run each definition, then load the variables. `defined`
    is filled with each name defined, its source and the object. Returns what could not be put
    back, one line each."""
    lost: list[str] = []
    for name, source in state.definitions:
        try:
            exec(compile(source, f"<{name}>", "exec"), namespace)
        except Exception as e:
            lost.append(f"could not define {name} again ({type(e).__name__}: {e})")
        else:
            defined[name] = (source, namespace.get(name))
    if state.variables:
        try:
            namespace.update(_loads(state.variables, namespace))
        except Exception as e:
            lost.append(f"the variables were reset ({type(e).__name__}: {e})")
    return lost


def _named(
    namespace: Mapping[str, object],
    given: Mapping[str, object],
    kept: Sequence[tuple[str, str]],
) -> dict[int, tuple[str, str]]:
    """What is saved by name, by the object's id: what the script defined, and what it was
    given that is not a plain value."""
    named: dict[int, tuple[str, str]] = {id(namespace[n]): ("defined", n) for n, _ in kept}
    for name, value in given.items():
        if not name.startswith("__") and not isinstance(value, _PLAIN):
            named.setdefault(id(value), ("given", name))
    return named


def local_function(value: object) -> str | None:
    """What `value` is, if it is a function that cannot be kept because it has no top-level
    name to be found by (`"a lambda"`, `"f, defined inside g"`); `None` for anything else."""
    if not isinstance(value, types.FunctionType):
        return None
    if value.__name__ == "<lambda>":
        return "a lambda"
    outer, local, _ = value.__qualname__.rpartition(".<locals>.")
    return f"{value.__name__}, defined inside {outer}" if local else None


def _not_kept(name: str, value: object, error: Exception) -> str:
    local = local_function(value)
    if local is not None:
        return f"{name} was not kept: it is {local}; only a top-level def is kept"
    return f"{name} was not kept ({type(error).__name__}: {error})"


def _pickled(
    values: dict[str, object],
    named: Mapping[int, tuple[str, str]],
    namespace: Mapping[str, object],
) -> tuple[bytes, list[str]]:
    """`values` as one pickle, without the names that cannot be kept (removed from `values`),
    and a line for each of those."""
    try:
        return _copied(values, named, namespace), []
    except Exception:
        lost: list[str] = []
        for name in sorted(values):
            try:
                _copied({name: values[name]}, named, namespace)
            except Exception as e:
                lost.append(_not_kept(name, values[name], e))
                del values[name]
        return _copied(values, named, namespace), lost


def save(
    namespace: Mapping[str, object],
    given: Mapping[str, object],
    defined: Mapping[str, tuple[str, object]],
    limit: int,
) -> tuple[State, list[str]]:
    """The state of `namespace`, and what was not kept, one line each. `given` is what the
    namespace started with (the tool functions, the modules), which is never saved; `defined`
    is each name a `def` or `class` bound, with its source and the object it made; `limit` is the
    most bytes of variables a state holds."""
    kept = [(n, s) for n, (s, made) in defined.items() if n in namespace and namespace[n] is made]
    names = {n for n, _ in kept}
    values = {
        n: v
        for n, v in namespace.items()
        if not n.startswith("__") and n not in names and not (n in given and v is given[n])
    }
    data, lost = _pickled(values, _named(namespace, given, kept), namespace)
    if len(data) > limit:
        lost.append(
            f"the variables were not kept ({len(data)} bytes is over the limit of {limit}): "
            "keep long text with store()"
        )
        values = {}
    return State(tuple(kept), data if values else b""), lost


class Slots:
    """`slots` in a script: `slots[id]` is the text of node `id` (a slot, a logged call, or any
    node of the session, on any branch); `KeyError` if there is no such node. `id in slots` says
    whether there is one; `slots` cannot be listed (`walk()` lists the conversation)."""

    def __init__(self, read: Callable[[int], str]) -> None:
        self._read = read

    @staticmethod
    def _id(key: object) -> int:
        if isinstance(key, Result):
            return key.node
        if isinstance(key, bool) or not isinstance(key, int | str):
            raise KeyError(f"a slot is named by its node id, not {type(key).__name__}")
        try:
            return int(key)
        except ValueError:
            raise KeyError(f"a slot is named by its node id, not {key!r}") from None

    def __getitem__(self, key: object) -> str:
        return self._read(self._id(key))

    def __contains__(self, key: object) -> bool:
        id = self._id(key)
        try:
            self._read(id)
        except KeyError:
            return False
        return True

    def __iter__(self) -> NoReturn:
        raise TypeError(
            "slots cannot be listed: walk() lists the conversation, slots[id] reads one"
        )

    def __repr__(self) -> str:
        return "slots[id]: the text of node id"
