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
| discoverability | error names tools and why, at every call, until renamed | one-line notice on the first call per cursor + docstring; can scroll out of context after compaction |
| risk | none: the wrong function is never called | a model that ignores the notice and calls bare `walk()` gets the helper, silently at that call |
| model-facing surface | reserved-name list in `code` description | `tools.name` form + reserved list; same length |
| `tools` | plain dict | dict with attribute access |
| python/tests lines vs base 8dbe0c44 | +106 / -7 | +151 / -10 |
