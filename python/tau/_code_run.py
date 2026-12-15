"""Running a script for code mode (D35 sections 2 and 3): the namespace, and the run.

A script is plain Python run with `exec` in the driver's process, on a worker thread. Its
namespace holds a function for each tool it can call, `store`, `recall` and `slots`, and a
reduced set of builtins: what composes values (`range`, `len`, `sorted`, the types, the
exceptions), no `open`, `eval`, `exec` or `input`, and an `import` that knows only `MODULES`.
This shapes what a script reaches for, so that its work goes through the tools, where it is
guarded and logged. **It is not a wall**: Python has ways around a reduced namespace, and a script
has the driver's own authority. Run code mode where running the model's code is acceptable.

A run is watched line by line: an abort stops it at its next line, and so does running past its
seconds (time waiting for a tool is not counted). What is not Python lines cannot be stopped: one
long call into C (`sum(range(10**12))`), or a script that catches everything in a loop.
"""

import ast
import builtins
import contextlib
import importlib
import json
import sys
import threading
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from types import CodeType, ModuleType
from typing import cast

from tau._code_names import files_hint
from tau._code_state import Result
from tau._protocols import Tool

MODULES = ("collections", "functools", "itertools", "json", "math", "re", "textwrap")
"""The modules a script has, and the only ones its `import` finds."""
SOURCE = "<code>"
"""The file name of a script, as its line numbers are reported against."""

_BUILTINS = (
    "abs",
    "all",
    "any",
    "ascii",
    "bin",
    "bool",
    "bytearray",
    "bytes",
    "callable",
    "chr",
    "classmethod",
    "complex",
    "dict",
    "dir",
    "divmod",
    "enumerate",
    "filter",
    "float",
    "format",
    "frozenset",
    "getattr",
    "hasattr",
    "hash",
    "hex",
    "id",
    "int",
    "isinstance",
    "issubclass",
    "iter",
    "len",
    "list",
    "map",
    "max",
    "min",
    "next",
    "object",
    "oct",
    "ord",
    "pow",
    "property",
    "range",
    "repr",
    "reversed",
    "round",
    "set",
    "setattr",
    "slice",
    "sorted",
    "staticmethod",
    "str",
    "sum",
    "super",
    "tuple",
    "type",
    "zip",
)


class Stopped(BaseException):
    """The run was stopped from outside: aborted, or out of time. Not an `Exception`, so a
    script's `except Exception` does not swallow it."""


class OutOfTime(Stopped):
    """The run used up its `seconds`: the `Stopped` that a hint of how a script waits follows."""


class ToolFailed(Exception):
    """A tool a script called answered an error: its message. A script sees it as `ToolError`."""


def _import(
    name: str,
    globals: Mapping[str, object] | None = None,
    locals: Mapping[str, object] | None = None,
    fromlist: Sequence[str] = (),
    level: int = 0,
) -> ModuleType:
    if level or name.split(".", maxsplit=1)[0] not in MODULES:
        found = (globals or {}).get("tools")
        tools: Mapping[str, object] = (
            cast("Mapping[str, object]", found) if isinstance(found, Mapping) else {}
        )
        wait = name == "time" and "sleep" in tools
        raise ImportError(
            f"cannot import {name}: a script has {', '.join(MODULES)}, and the tools for "
            "everything else"
            + ("; to wait, call the sleep tool: sleep(seconds)" if wait else "")
            + files_hint(name, tools)
        )
    return builtins.__import__(name, globals, locals, fromlist, level)


def safe_builtins() -> dict[str, object]:
    """The builtins a script is given (the module docstring)."""
    safe: dict[str, object] = {name: getattr(builtins, name) for name in _BUILTINS}
    safe.update(
        (name, value)
        for name, value in vars(builtins).items()
        if isinstance(value, type) and issubclass(value, BaseException)
    )
    safe["__build_class__"] = builtins.__build_class__
    safe["__import__"] = _import
    return safe


def _described(tool: Tool, names: Sequence[str]) -> str:
    properties = cast("Mapping[str, Mapping[str, object]]", tool.parameters.get("properties", {}))
    required = cast("Sequence[str]", tool.parameters.get("required", ()))
    lines = [f"{tool.name}({', '.join(names)})", "", tool.description]
    for name in names:
        about = properties[name]
        kind = about.get("type", "any")
        need = "" if name in required else ", optional"
        says = about.get("description")
        lines.append(f"  {name} ({kind}{need})" + (f": {says}" if says else ""))
    return "\n".join(lines)


def positional(parameters: Mapping[str, object]) -> tuple[str, ...]:
    """The order a tool function takes its arguments in, for a tool's JSON Schema `parameters`:
    the required ones in the order `required` lists them, then the others in the order
    `properties` lists them. A schema's properties may come in any order (a map, often sorted
    by name: `read`'s are `limit, offset, path`), while `required` is a list its author wrote:
    `read("x.txt")` is `read(path="x.txt")`."""
    properties = cast("Mapping[str, object]", parameters.get("properties", {}))
    required = [
        name for name in cast("Sequence[str]", parameters.get("required", ())) if name in properties
    ]
    return (*required, *(name for name in properties if name not in required))


def tool_function(tool: Tool, call: Callable[[str, str], Result]) -> Callable[..., Result]:
    """The function a script calls `tool` by: its arguments are the tool's, by keyword or in
    `positional` order, and it returns the tool's answer as a `Result` (`ToolFailed` if the tool
    answered an error). `call(name, args_raw)` makes the call."""
    names = positional(tool.parameters)

    def function(*args: object, **kwargs: object) -> Result:
        if len(args) > len(names):
            raise TypeError(
                f"{tool.name}() takes {len(names)} arguments ({', '.join(names)}), not {len(args)}"
            )
        given = dict(zip(names, args, strict=False))
        twice = sorted(given.keys() & kwargs.keys())
        if twice:
            raise TypeError(f"{tool.name}() got {twice[0]} twice")
        return call(tool.name, json.dumps({**given, **kwargs}))

    function.__name__ = function.__qualname__ = tool.name
    function.__doc__ = _described(tool, names)
    return function


def _definition(lines: Sequence[str], node: ast.stmt) -> tuple[str, str] | None:
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return None
    first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    return node.name, "\n".join(lines[first - 1 : node.end_lineno])


@dataclass(frozen=True)
class Script:
    """A script, compiled: `body` runs it, `last` (if its last statement is an expression) is
    that expression, whose value is the script's; `definitions` are its top-level `def`s and
    `class`es as `(name, source)`; `lines` its source lines."""

    body: CodeType
    last: CodeType | None
    definitions: tuple[tuple[str, str], ...]
    lines: tuple[str, ...]

    @staticmethod
    def of(source: str) -> "Script":
        """Compile `source`; `SyntaxError` if it is not Python."""
        tree = ast.parse(source, SOURCE)
        lines = tuple(source.splitlines())
        found = (_definition(lines, node) for node in tree.body)
        definitions = tuple(d for d in found if d is not None)
        last: CodeType | None = None
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            value = cast("ast.Expr", tree.body.pop()).value
            last = compile(ast.Expression(value), SOURCE, "eval")
        return Script(compile(tree, SOURCE, "exec"), last, definitions, lines)

    def line_of(self, error: BaseException) -> str:
        """Where in the script `error` was raised, as ` (line N: the line)`; `""` if it was not
        raised under one of its lines."""
        at: int | None = None
        trace = error.__traceback__
        while trace is not None:
            if trace.tb_frame.f_code.co_filename == SOURCE:  # rules: allow(frame): Python's name
                at = trace.tb_lineno
            trace = trace.tb_next
        if at is None or at > len(self.lines):
            return ""
        return f" (line {at}: {self.lines[at - 1].strip()})"


@dataclass(frozen=True)
class Ran:
    """How a run ended: the `value` of the script's last expression, or the `error` that ended
    it (an exception of the script's, or `Stopped`)."""

    value: object = None
    error: BaseException | None = None


class Run:
    """One run of a script on a worker thread, watched: `stop()` from any thread ends it at
    its next line, and so does using up its `seconds`. `waiting()` wraps what the script waits
    for (a tool), which is not counted."""

    def __init__(self, seconds: float) -> None:
        self._seconds = seconds
        self._left = seconds
        self._since = time.monotonic()
        self._waiting = False
        self._stopped = threading.Event()

    def stop(self) -> None:
        self._stopped.set()

    def check(self) -> None:
        """`Stopped` if the run is to end. While it waits, only an abort ends it: the lines run
        then (the wait's own Python, traced like the script's) are not the script's time."""
        if self._stopped.is_set():
            raise Stopped("the call was aborted")
        if not self._waiting and time.monotonic() - self._since > self._left:
            raise OutOfTime(
                f"the script ran for over {self._seconds:g} s, not counting its tool calls"
            )

    @contextlib.contextmanager
    def waiting(self) -> Generator[None]:
        self._left -= time.monotonic() - self._since
        self._waiting = True
        try:
            yield
        finally:  # in this order: each line is checked before it runs
            self._since = time.monotonic()
            self._waiting = False

    def _watch(self, _where: object, _event: str, _arg: object) -> object:
        self.check()
        return self._watch

    def execute(self, script: Script, namespace: dict[str, object]) -> Ran:
        """Run `script` in `namespace`, on the calling thread."""
        before = sys.gettrace()
        self._since = time.monotonic()
        sys.settrace(cast("Callable[..., object]", self._watch))  # pyright: ignore[reportArgumentType]
        try:
            exec(script.body, namespace)
            return Ran(None if script.last is None else eval(script.last, namespace))
        except BaseException as e:
            return Ran(error=e)
        finally:
            sys.settrace(before)


def modules() -> dict[str, object]:
    """The modules a script starts with, by name."""
    return {name: importlib.import_module(name) for name in MODULES}
