# D37: A script's hooks, and bots (`pre_sample(f)`, `unhook(f)`)

**Status:** proposed 2026-12-08; built on branch `code-mode` as a proof of concept, awaiting
review. Sections 1 and 2 as changed by D39 §4 (hook groups, a hook's state on the reference walk)
are built on `exp/TAU-q-cursor-reference`: proposed, pending John. Builds on D35 (`code`) and D36 (`jobs`, programmed cursors).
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
so it is a decorator too (`@pre_sample` on the `def`; the kept source leaves the decorator out,
so the next script that defines it again installs nothing). `unhook(f)` removes it. **Proposed,
2026-12-11 (D39 §1 and §4), pending John:**

- **A hook runs from the state its script left.** The hooks one `code` call installs are a
  **hook group**. The record is written when the call's script ends, naming the `code_state`
  node it left (D35 §4), which the group's hooks share; the state is written then even where it
  would be empty. A script that fails installs and removes nothing: its `pre_sample` and
  `unhook` act inside it as before (what they return, the errors they raise), and are dropped at
  its end. Installing a name again moves it to the new group; `unhook(f)` removes the name
  wherever it is, so a script that cannot see a hook names it with a function of its name; a
  group with no name left is dropped.
- The record is a `Custom` node of kind `code_hooks`, written as a value (D39 §1) under the
  cursor's reference, which moves to it: a JSON list of groups, each `{"hooks": [names],
  "state": id}`. Groups run in the order they were installed, and a group's hooks in the order
  its call installed them; a name installed again goes last, with its new group. A cursor with
  no configuration branch (D39 §1: no reference, or one on a plain line) first gets an unset
  `Config` under the node it was opened at, and the record under that: the branch names no
  config.
- A hook and its script part at the install. A script's variables stay on the line
  (D35 §4): what later scripts on that line do does not reach the hook, and what the hook does
  is not seen there. `pre_sample(f)` again gives the hook the state of that call.
- **A cursor's hooks are those of the last `code_hooks` node on its configuration branch** (the
  part of its reference walk below the unset `Config` nearest its reference, D39 §1), so they go
  where the cursor goes: moved, compacted, pruned, resumed or reopened, it keeps them with no
  change to those extensions. A cursor opened on a line where another installed hooks has none
  (it has no reference). A job's reference walk goes through its `job` node, not its starter's
  reference, so a job started from a cursor with hooks has none until its own script installs
  one. Definitions do carry over (D36 §4), so an agent defines a handler once and starts bots with
  it later: `code("pre_sample(triage); start()", background=true)`.
- The name is the hook point's own. A script's hook is not a real `pre_sample` hook, though: it
  cannot edit the draft or the tool list. It answers the sample or lets it go.

### 2. How a hook fires: as a `code` call

When a sample is due on a cursor with hooks and its walk ends in input no reply has answered,
`CodeMode`'s own `pre_sample` hook answers the sample with a call of `code` whose source is
`f(messages)` for each hook (a **firing**; its call id is `hook<N>`). No model is asked.

- **Proposed, 2026-12-11 (D39 §4), pending John.** A firing runs each group in a namespace of its
  own, restored from the group's state, with what every script is given (the tools, `messages`,
  `parent`, ...), whatever the line where the cursor stands defines. Then it saves each
  namespace as a script's is saved. A group whose state is unchanged writes nothing. For each
  that changed, a new `code_state` node is written as a value under the cursor's reference, each
  under the last, then a `code_hooks` node naming them, and the reference moves there. A firing
  writes no state on the line: a script there afterwards restores the line's own. Cursors that
  share a reference and fire alike meet on the same nodes; one whose state differs branches.
- A firing that fails keeps its states (as a failed script's state is kept) and changes no hook.
- In a firing, `unhook(f)` removes `f` from its group (a bot that removes its last hook is over,
  section 3), and `pre_sample(g)` installs `g` in the group of the hook that called it, sharing
  its state; `g` runs from the next firing. `g` is a function that state defines.
- The function runs as a tool call, so it has every tool, each through its guards, and is logged
  and abortable as any script is. A real hook has no running call and so no tools (D35, "not
  decided"): this is why a script's hook is not one.
- `messages` is the new input, each as `walk()` gives a node, and is in every script's
  namespace. A message another cursor sent has `sender` (`job:2:1`, `agent:0:1`, `cursor 3`),
  and its `text` is without the `[sender] ` the node's text begins with.
- Several inputs that arrive together are one call with all of them.
- What the call answers is the reply: what the hooks printed, then what the last one returned.
  On a cursor with a model, a hook that answers nothing (returns `None`, prints nothing) lets
  the model sample; it sees the call and its result.

### 3. A bot: a job with a hook

A job whose script installs a hook is a **bot**. `Jobs` keeps it: at the end of a step its
cursor is not closed and nothing is sent while a `code_hooks` node on its configuration branch
names a hook. A bot that is moved keeps working where it is put: a message to it is written there and its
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

- It is recorded as a `Custom` node of kind `code_reads` written as a value (D39 §1) under the
  cursor's reference when it changes, even by a script that then fails, and read from its
  configuration branch, as hooks are (proposed, D39 §4). It is not a kept variable and is not inherited: a
  job starts with it false.
- A variable, not an argument on every tool: the script is the only caller that needs it.

**`receive()`** in a script returns the messages sent to its cursor and not yet taken, and
removes them: for a script that keeps running and must hear without ending its step. Each is
logged as a `code_received` node beside the reply. A message can reach a job between its
cursor being opened and its first step; it is then input on the walk, and the first
`receive()` of the job's own script returns it with the rest. The `code` tool's description says the two together, where `receive()` is
introduced: set `job_can_read = True` first to get the results of what the script starts. A
background script's prints reach its starter only in the report that ends it (a bot's: its last
hook's); `send` is how it says anything sooner. `messages` is what arrived before the script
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
