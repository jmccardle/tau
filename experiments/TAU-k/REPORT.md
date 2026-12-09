# TAU-k: fail early when a tool's name collides with a code-mode helper

Base: 8dbe0c44. Branch: exp/TAU-k-name-collisions.

## What changed
- `python/tau/_code_mode.py`: `_Session.namespace()` now builds the helpers dict first, then calls
  `_refuse_collisions(functions, {**modules(), **helpers})`. The reserved set is derived from the
  dicts the namespace is made of (plus `print`, `job_can_read`, `__builtins__`, `__name__`), so it
  cannot drift from the `given.update` calls. Any tool that is not an identifier, or is in that
  set, makes the `code` call raise `ToolError` listing every such tool with its reason (a module /
  a helper / not an identifier). Previously: non-identifiers were dropped silently, modules and
  helpers silently overwrote the tool.
- `recall` is not a collision (the script's `recall` deliberately wraps the tool, D38).
- `store` stays excluded from `tools[...]`: it is CodeMode's own tool and the script's `store`
  is that same operation, so nothing is lost and the name is not a collision.
- Docs: `code` docstring, `docs/reference/extensions.md` (generated from it; edited by hand because
  `scripts/api_docs.py` needs the `tau_tokens` wheel, not built here), D35 section 2 "Reserved names".
- Tests (tests/behavior/test_code_mode.py, four modes each): `walk`, `json`, `my-tool` (+ `print`,
  reported together), and a non-colliding tool by name and via `tools["x"]`.

## Design note
The error fires on every `code` call while a colliding tool is registered, so `tools["name"]` is
NOT a workaround for a colliding tool (the call never runs); the fix is to rename the tool where
it is defined. `tools[...]` remains the way to reach any non-colliding tool by string.
The `print` rule only covers the name `print`; tools named like other safe builtins (`len`,
`sorted`, ...) still shadow them as before (not in scope; worth a follow-up).

## Tests
- test_code_mode.py + test_tool_caller.py + test_jobs.py: 284 passed (`-n 2`).
- Whole tests/behavior at `-n 2`: 5294 passed, 18 skipped.
- ruff format/check clean on touched python. `scripts/api_docs.py --check` not run (missing tau_tokens).

## kevin-backpack @ 7b37c40
Cloned to /home/john/Development/wk-worktrees/kevin-backpack-KX2. `robot_eyes` exposes `look`;
`navigator` exposes `car` and `route`. Loading both classes against this tau, none of `look`,
`car`, `route` is a module, helper or non-identifier, so they get NO error and do not collide
at that commit. The collision from midlife must therefore come from other tools in the full
Kevin stack (or a later kevin-backpack change); the new error would name them. Not
reproduced from this repo alone (the bench tau venv /fast/john/wk/KX-9 does not exist here).

## TAU-k2: builtin names
- A script's `__builtins__` is a curated dict, not the module: `safe_builtins()` (a fixed list
  of functions and types, every exception class, `__build_class__`, `__import__`) plus the
  script's own `print`. Notably: abs all any ascii bin bool bytearray bytes callable chr
  classmethod complex dict dir divmod enumerate filter float format frozenset getattr hasattr
  hash hex id int isinstance issubclass iter len list map max min next object oct ord pow
  property range repr reversed round set setattr slice sorted staticmethod str sum super tuple
  type zip, and `print`. No `open`, `input`, `eval`, `exec`, `compile`, `globals`, `vars`.
- Implementation: `namespace()` builds that dict once (`shown`), passes it to
  `_refuse_collisions` and installs the same object as `__builtins__`, so the set cannot drift.
  Reason text: "shadowed by a builtin of that name in a script". A tool named `len` or `sorted`
  is refused (tests added). Module and helper reasons take precedence over builtin.
- Risky names: a tool's global would shadow the builtin for every script (and for the helpers'
  callers). Names from the reduced set that real extensions plausibly use: `format`, `filter`,
  `map`, `min`, `max`, `hash`, `id`, `iter`, `next`, `dir`, `type`, `set`, `sum`, `round`,
  `property`. Not affected (not in the set, so still allowed): `open`, `input`, `eval`, `exec`,
  `compile`. No tau built-in tool (read write edit grep find bash fetch search recall store
  code) or test fixture uses any reserved builtin name (checked FakeTool names in tests/). John may
  prefer a namespace (e.g. only `tools[...]`) over refusal for the plausible ones; the refusal is
  implemented as asked, nothing is silently allowed.
- Tests: the three named suites 288 passed; full tests/behavior at -n 2: 5298 passed, 18 skipped.
