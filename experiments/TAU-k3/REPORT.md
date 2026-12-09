# TAU-k3: a `tools` namespace instead of refusing (branch exp/TAU-k3-tool-namespace)

Branched from the refusal tip ae1f061d (exp/TAU-k-name-collisions, untouched). Motivation: midlife
KX-2 on 059445dd, where a harness-only `walk` tool took code mode to 0/14 for the whole session.

## Design
- `tools` is a `dict` subclass (`_Tools`): `tools["name"]` for every tool (including `my-tool`),
  `tools.name` for identifiers; unknown attribute -> `AttributeError` listing the tools.
- A tool is also bound by bare name only when free: not a module, not a builtin (the script's own
  `__builtins__` dict), not a helper, an identifier. Helpers, modules and builtins keep their names.
- Never silent, never a session failure. Mechanism: the first `code` call of a cursor appends one
  bracketed line naming every shadowed tool and why, plus the `code` description says every tool is
  also `tools.name` and which names are reserved. Chosen over a per-session description (the
  description is a static docstring; tool descriptions are not regenerated per session) and over
  NameError hints (a shadowed name does not raise: bare `walk()` silently runs the helper, so
  the message must come before the script, not after it fails). Said once per cursor, not per call.
- `store`: stays out of `tools`. The script's `store(text)` is CodeMode's own operation, the same
  one the model-facing tool does, so nothing is hidden; exposing `tools.store` would add a
  second spelling with a different return (`"node N"` text vs the int id).
- `recall` still is the script's wrapper returning ids (D38).

## Tests
Five new scenarios (x4 modes): `walk` bare is the helper, `tools.walk()` the tool, later scripts work;
`json`, `len` keep the module and builtin and are reachable via `tools.`; `my-tool` via
`tools["my-tool"]`; the first-call notice (asserted, once only, nothing for free names); no collisions
-> no notice, bare and `tools.x` both work; unknown `tools.nope`. Three named suites: 292 passed;
tests/behavior at -n 2: 5302 passed, 18 skipped.

## Versus the refusal branch
| | refusal (ae1f061d) | namespace (this) |
|---|---|---|
| session survival | one bad name fails every `code` call (0/14 in KX-2) | unaffected; every script runs |
| discoverability | error names tools and why, at every call, until renamed | first-call notice + docstring, and a per-script note for each bare read of a shadowed name (survives compaction) |
| risk | none: the wrong function is never called | bare `walk()` runs the helper, but the script's result carries a note on every such script (TAU-k3b); only run-time-built names escape it |
| model-facing surface | reserved-name list in `code` description | `tools.name` form + reserved list; same length |
| `tools` | plain dict | dict with attribute access |
| python/tests lines vs base 8dbe0c44 | +106 / -7 | +151 / -10 |

## TAU-k3b: a warning on every bare use of a shadowed name
Before a script runs, `_misuses` parses it with `ast` and finds `Name` loads (calls and plain
references) whose id is a tool name that is shadowed by a helper, module or builtin. Each such name
gives one line in the result, on every script that does it, in order of first read:
`[note: \`walk\` here is the script's helper; the tool named walk is tools.walk]` (kind is helper,
module or builtin). The script runs regardless. Not flagged: `tools.walk`, `tools["walk"]`,
non-identifier tools (no bare name can mean them), scripts with no such read.
Limits: scopes are not told apart, so a name bound anywhere in the script (assignment, loop or
`with` target, `def`, `class`, parameter, import, `except as`, `del`, walrus, comprehension variable)
is skipped, even if the read is in another scope; a name kept from an earlier script's variables is
not seen as bound; `globals()`/`getattr`/`eval`-style indirect reads are not examined; a script that
does not parse adds nothing (running it reports its `SyntaxError`).
Tests (x4 modes): bare read warns once per name and the helper still runs; the warning repeats on a
later script while the first-call notice does not; a module and a builtin are noted in read order;
`tools.walk`, `tools["walk"]`, `walk = 3`, and `def f(walk)` do not warn; a session with a shadowed tool
but no use of it, and a SyntaxError, do not warn. Three suites: 312 passed; behavior at -n 2: 5322 passed, 18 skipped.
