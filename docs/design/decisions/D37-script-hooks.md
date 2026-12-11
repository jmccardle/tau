# D37: A script's hooks, and bots (`pre_sample(f)`, `unhook(f)`)

**Status:** proposed 2026-12-08; built on branch `code-mode` as a proof of concept, awaiting
review. Builds on D35 (`code`) and D36 (`jobs`, programmed cursors).
Companion: the guide, `docs/guide/built-ins.md` ("Let a script answer in place of the model").

## Context

A background job (D36) is one call in one step: it can send, and it cannot receive. A job that
starts other jobs has nowhere for their results to land, so D36 refused it. The case wanted is the
**secretary**: an agent starts a background script, which starts several sub-agents, reads what
they send as it arrives, decides with plain code (or a classifier behind a tool) what matters,
and sends its starter one message at the end. The agent pays one model call for all of it.

A cursor that receives is one that takes more than one step. What answers its samples must then
be kept in the tree (I7), and be changeable while it runs: the hooks installed are its state
machine.

## Decision

### 1. `pre_sample(f)` and `unhook(f)` in a script

`pre_sample(f)` installs `f`, a function a script defined with a top-level `def`; it returns `f`,
so it is a decorator too. `unhook(f)` removes it. **Proposed, 2026-12-11 (D39 §4), pending
John:** each change appends a `Custom` node of kind `code_hooks` under the cursor's reference
(D39 §1) and moves the reference to it, holding each hook installed after it as its name and the
source of its `def` (a JSON list of `{name, source}`). A cursor with no reference has the first
hung under the end of its line's prefix, until D39 §2's unset `Config` is built.

**Proposed, 2026-12-11 (D39 §4), not built:** a hook runs from the state its installing script
left, not from the line where its cursor stands. The `code_hooks` node names that `code_state`
node for each group of hooks one call installed; a firing that changes the state appends the new
one under the cursor's reference. This replaces the first bullet below.

- The function is already kept: D35 §4 saves a top-level `def` as source and runs it again for
  the next script. A hook is a name in that namespace. Script variables stay on the context walk
  (D35 §4), so where a moved cursor stands the name may not be defined: the hook's call then
  runs the source its definition holds first. Where the name is defined, that definition runs.
- **A cursor's hooks are those of the last `code_hooks` node on its reference walk**, so they go
  where the cursor goes: moved, compacted, pruned, resumed or reopened, it keeps them with no
  change to those extensions. A cursor opened on a line where another installed hooks has none
  (it has no reference). A job's reference walk starts at its `job` node, so a job started from a
  cursor with hooks has none until its own script installs one. Definitions do carry over (D36
  §4), so an agent defines a handler once and starts bots with it later:
  `code("pre_sample(triage); start()", background=true)`.
- The name is the hook point's own. A script's hook is not a real `pre_sample` hook, though: it
  cannot edit the draft or the tool list. It answers the sample or lets it go.

### 2. How a hook fires: as a `code` call

When a sample is due on a cursor with hooks and its walk ends in input no reply has answered,
`CodeMode`'s own `pre_sample` hook answers the sample with a call of `code` whose source is
`f(messages)` for each hook. No model is asked.

- The function runs as a tool call, so it has every tool, each through its guards, and is logged
  and abortable as any script is. A real hook has no running call and so no tools (D35, "not
  decided"): this is why a script's hook is not one.
- `messages` is the new input, each as `walk()` gives a node, and is in every script's
  namespace. A message another cursor sent has `sender` (`job:2:1`, `agent:0:1`, `cursor 3`),
  and its `text` is without the `[sender] ` the node's text begins with.
- Several inputs that arrive together are one call with all of them.
- What the call answers is the reply. On a cursor with a model, a hook that answers nothing
  (returns `None`, prints nothing) lets the model sample; it sees the call and its result.

### 3. A bot: a job with a hook

A job whose script installs a hook is a **bot**. `Jobs` keeps it: at the end of a step its
cursor is not closed and nothing is sent while a `code_hooks` node on its reference walk names a
hook. A bot that is moved keeps working where it is put: a message to it is written there and its
hook's reply lands there (D39's watcher).

- A message to it starts a step, which its hook answers. A sample no hook answered is answered
  by `Jobs` with what the last call said, so a bot never asks a model.
- **A bot is over when it has no hook left** at the end of a step. What that last call answered
  is sent to its starter as the job's result, and its cursor is closed.
- What a bot starts reports to it: section 4.
- **Failures are said.** A bot whose own script fails is over, hooks or not, and its starter is
  told as for any job. A hook's call that fails leaves the bot there and sends its starter
  `[job:P:N] a hook failed:` and the error: a bot that fails in silence is waited for for ever.
- `jobs()` shows a bot at rest as `waiting for messages (f)`. `cancel` ends it.
- A timer needs no tool: `code("sleep(60); send('tick')", background=true)` from a bot is a
  message to itself in a minute. A script may call `code` for this and nothing else (D35 §1,
  §2).

### 4. `job_can_read`, and `receive()`

What a job starts reports to the job's parent (D36 §3), because a job cannot read. A script
that can says so with a variable: **`job_can_read = True`**. From then on what it starts is
labelled for its own cursor, so their results and their `send` come to it. It is read at each
call the script makes, so a script may turn it on for some of what it starts and off for the
rest. `pre_sample(f)` sets it: a script that installs a hook means to hear.

- It is recorded as a `Custom` node of kind `code_reads` appended under the cursor's reference
  when it changes, and read from its reference walk, as hooks are (proposed, D39 §4). It is not a kept variable and is not inherited: a
  job starts with it false.
- A variable, not an argument on every tool: the script is the only caller that needs it.

**`receive()`** in a script returns the messages sent to its cursor and not yet taken, and
removes them: for a script that keeps running and must hear without ending its step. Each is
logged as a `code_received` node beside the reply. A message can reach a job between its
cursor being opened and its first step; it is then input on the walk, and the first
`receive()` of the job's own script returns it with the rest. `messages` is what arrived before the script
began; `receive()` is what arrived since.

## Consequences

- A hook that sends to its own cursor, or two bots that answer each other, loop until
  cancelled. Each round is a step: `step_limit` does not bound it (input restarts its count).
- A hook on a model's own cursor runs before the model on every message, a person's too.
- A bot's replies are nodes on its walk; a bot that lives long has a long walk. Nothing compacts
  it.
- A script cannot see, remove or reorder other extensions' hooks: those are the config's.

## Not decided


- Other hook points for a script (`pre_input` to drop or rewrite a message before it is
  written, `pre_tool`, `post_step`): none was needed for the secretary.
- Changing a bot's hooks from outside it. Today: send it a message its hook understands, or
  cancel it and start another.
- A structured sender on the node itself, in place of the `[sender] ` its text begins with.
