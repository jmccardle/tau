"""A script's names for its tools (D35, "Tools whose names a script has for something else").

Every tool is `tools["name"]`, and `tools.name` for an identifier. A tool is also a bare function
only where its name is free: not a module, a builtin or a helper of the script, and an identifier.
A tool that is not is **shadowed**, and is never silently so: the first `code` call of a cursor
says which (`notice`), and each script that reads a shadowed name bare is told what it got
(`misuses`).

A script that reaches for what it does not have is pointed to the tool that does it: an import
of `os` or a call of `open` to `read` and `bash` (`files_hint`), and a tool's name in the wrong
case (`Agent`) to the tool (`name_hint`), and one stopped for its time to how a script waits
(`wait_hint`).
"""

import ast
from collections.abc import Callable, Collection, Mapping, Sequence

from tau._code_state import Result

_NOT_IDENTIFIER = "not a Python identifier"


class Tools(dict[str, Callable[..., Result]]):
    """`tools` in a script: every tool as a function, by `tools["name"]` for any name and by
    `tools.name` for an identifier. A tool whose name a script already has for something else
    (a helper, a module, a builtin) is reachable only here."""

    def __getattr__(self, name: str) -> Callable[..., Result]:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(f"no tool {name!r}: `tools` has {', '.join(self)}") from None

    def __repr__(self) -> str:
        return f"tools: {', '.join(self)}"


def shadowed(
    functions: Mapping[str, Callable[..., Result]],
    reasons: Sequence[tuple[str, Mapping[str, object]]],
) -> dict[str, str]:
    """The tools a script cannot call by bare name, each with the reason. `reasons` are the kind
    of each set of names (`"a module"`, `"a helper"`, `"a builtin"`) with the dicts the namespace
    is built from, so this cannot drift from it. `recall` is not one (the script's `recall` wraps
    the tool, D38) and nor is `store` (CodeMode's own tool, left out of `tools`: the script's
    `store` is that same operation)."""
    out: dict[str, str] = {}
    for name in functions:
        if not name.isidentifier():
            out[name] = _NOT_IDENTIFIER
        elif name != "recall":
            for kind, names in reasons:
                if name in names:
                    out[name] = f"shadowed by {kind} of that name"
                    break
    return out


def _rebound(tree: ast.AST) -> set[str]:
    """Every name the script binds anywhere (assignment, loop and `with` targets, `def`, `class`,
    parameters, imports, `except ... as`, `del`, walrus, comprehension variables)."""
    names: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store | ast.Del):
            names.add(n.id)
        elif isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(n.name)
        elif isinstance(n, ast.arg):
            names.add(n.arg)
        elif isinstance(n, ast.alias):
            names.add((n.asname or n.name).split(".")[0])
        elif isinstance(n, ast.ExceptHandler) and n.name:
            names.add(n.name)
    return names


def misuses(source: str, shadowed: dict[str, str]) -> list[str]:
    """A note for each bare name the script reads that is a helper, module or builtin and also
    the name of a tool, in the order first read. Reading `tools.walk` or `tools["walk"]` is not a
    bare name. A name the script binds anywhere is skipped (scopes are not told apart, so a
    rebinding in one function hides a use in another). A script that does not parse says
    nothing: running it reports its `SyntaxError`."""
    ours = {n for n, why in shadowed.items() if n.isidentifier() and why != _NOT_IDENTIFIER}
    if not ours:
        return []
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    skip = _rebound(tree)
    reads = sorted(
        (n.lineno, n.col_offset, n.id)
        for n in ast.walk(tree)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in ours - skip
    )
    notes: dict[str, str] = {}
    for _, _, name in reads:
        kind = shadowed[name].removeprefix("shadowed by a ").removesuffix(" of that name")
        notes.setdefault(
            name,
            f"note: `{name}` here is the script's {kind}; the tool named {name} is tools.{name}",
        )
    return list(notes.values())


_FILES = frozenset({"os", "subprocess", "pathlib", "shutil", "glob", "io", "open"})
"""What a script reaches for to touch files or run a process: modules, and the builtin `open`."""


def files_hint(name: str, tools: Collection[str]) -> str:
    """For `name`, a module or builtin a script reaches for to touch files or run a process
    (`os`, `open`, ...): `"; files are tools: read(path=...), bash(command=...)"`, naming those
    of the two it has; `""` for any other name, or with neither tool."""
    if name.split(".", maxsplit=1)[0] not in _FILES:
        return ""
    shown = [f"{t}({a}=...)" for t, a in (("read", "path"), ("bash", "command")) if t in tools]
    return f"; files are tools: {', '.join(shown)}" if shown else ""


def name_hint(
    error: BaseException, tools: Collection[str], registered: Collection[str] = ()
) -> str:
    """What to add to a script's `NameError`: the files hint (`files_hint`) for `open`; for a
    tool of the session's (`registered`) that the script cannot call (`tools` are those it can),
    that it is not offered; or, for a name that is a tool's but for its case (`Agent`, `Bash`),
    that tool's name."""
    name = getattr(error, "name", None) if isinstance(error, NameError) else None
    if not isinstance(name, str):
        return ""
    if found := files_hint(name, tools):
        return found
    if name in registered and name not in tools:
        return (
            f"; tool not offered: {name}: a script calls only the tools its cursor was offered "
            "(a hook's or a job's: when it was installed or started)"
        )
    same = [t for t in tools if t != name and t.lower() == name.lower()]
    return f"; names are case-sensitive: the tool is {same[0]}(...)" if same else ""


def wait_hint(lines: Sequence[str], tools: Collection[str]) -> str:
    """What to add to the error of a script stopped for its time, given its source `lines`: that
    `receive()` does not wait, if it calls it, and the `sleep` tool, if it has it (a tool's time
    is not the script's)."""
    sleeps = "sleep" in tools
    if any("receive(" in line for line in lines):
        then = "call sleep(seconds) between receive() calls, or " if sleeps else ""
        return (
            f"; receive() does not wait: to wait for messages, {then}use Bot(on_message=...) "
            "in a background script"
        )
    return "; to wait, call sleep(seconds): a tool's time is not counted" if sleeps else ""


def notice(shadowed: dict[str, str]) -> str:
    """What the first `code` call of a cursor says about the tools it cannot call by name."""
    listed = "; ".join(f"{n!r} ({why})" for n, why in shadowed.items())
    return (
        "these tools are reachable only as tools[name] (tools.name for an identifier), because "
        f"the bare name is something else in a script: {listed}"
    )
