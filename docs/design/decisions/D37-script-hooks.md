# D37: A script's hooks, and bots (`pre_sample(f)`, `unhook(f)`, `Bot(...)`)

**Status:** accepted 2026-12-14, built for 0.19.0, with sections 1 and 2 as changed by D39 §4
(hook groups, a hook's state on the reference walk) and section 5 (`Bot(...)`, added
2026-12-13). Builds on D35 (`code`) and D36 (`jobs`, programmed cursors).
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
so the next script that defines it again installs nothing). `unhook(f)` removes it. **Since
2026-12-11 (D39 §1 and §4):**

- **A hook runs from the state its script left.** The hooks one `code` call installs are a
  **hook group**. The record is written when the call's script ends, naming the `code_state`
  node it left (D35 §4), which the group's hooks share; the state is written then even where it
  would be empty or unchanged (a script that installs nothing and changes nothing writes none:
  D35 §4). A script that fails installs and removes nothing: its `pre_sample` and
  `unhook` act inside it as before (what they return, the errors they raise), and are dropped at
  its end. Installing a name again moves it to the new group; `unhook(f)` removes the name
  wherever it is, so a script that cannot see a hook names it with a function of its name; a
  group with no name left is dropped.
- The record is a `Custom` node of kind `code_hooks`, written as a value (D39 §1) under the
  cursor's reference, which moves to it: a JSON list of groups, each `{"hooks": [names],
  "state": id, "reach": [tool names]}`. **`reach`** (amended 2026-12-13: the reach
  rule) is what the group's hooks may call: the tools the `code` call
  that installed it could call (the offer of the sample that made a model's call; a job's reach
  for its script), captured at the install. It is written only when that offer was narrowed (a
  `pre_sample` hook chose it); a group installed where nothing narrowed the offer has no `reach`,
  and reaches every tool, one registered after the install too. Installing a name again moves it to the new group, and
  so to that group's reach: reinstalling captures the offer of now. A group written before has
  no `reach`, and reaches every tool, as it did. Groups run in the order they were installed, and a group's hooks in the order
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

- **Since 2026-12-11 (D39 §4):** a firing runs each group in a namespace of its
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
- The function runs as a tool call, so it has the tools its group reaches (amended 2026-12-13,
  the reach rule: it had every tool), each through its guards,
  and is logged and abortable as any script is. A tool outside the reach is not a function in
  it (a `NameError` that says `tool not offered: X`), and a tool it calls that takes a
  `ToolCaller` reaches no more (`tool not offered: X`). A hook a firing installs joins the
  firing's group, so it reaches no more than the hook that installed it, never wider; a job a
  firing starts reaches the group's reach (D36 §3). A real hook has no running call and so no tools (D35, "not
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
- Since 2026-12-13, the starter's message says the bot is still running:
  `[job:P:N] a hook failed; the bot is still running:` and the error (section 5).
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
  configuration branch, as hooks are (D39 §4). It is not a kept variable and is not inherited: a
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

### 5. `Bot(...)`: a bot of plain functions

Added 2026-12-13. Models (a local Qwen 35B in the stories) confused a bot,
which runs when a message arrives, with a loop that acts every N seconds: they put loops in hooks
that never ran, or wrote `receive()` loops without `job_can_read`. `Bot(on_message=f, every=g,
rate=s)` in a background script is sugar over sections 1 to 4 that says which is which; nothing
it does is new to the tree, and `pre_sample`, `unhook`, `receive()` and `job_can_read` stay as
they are. Its three shapes: an inbox aggregator `Bot(on_message=scan, every=send_update,
rate=30)`, a secretary `Bot(on_message=report)`, a watcher `Bot(every=check, rate=30)`.

- **One hook.** `Bot` defines and installs `bot_hook`, a top-level `def` it writes, sharing the
  script's variables as any hook does (section 1). Its firing calls `on_message(m)` once for
  each message (one dict, as `messages` gives it: `text`, `sender`, `by`), so variables are
  saved per firing and the bot is at rest between firings. `on_message` and `every` are the
  script's own top-level defs: `def f(m)` and `def g()` (`every` reads what `on_message` kept).
- **The timer is a job.** With `every`, `Bot` starts a second job, a script that sleeps `rate`
  seconds and sends the bot `tick`, in a loop that ends on the first send that fails: when the
  bot's cursor is not open (cancelled, over, closed). Its ticks are messages; `bot_hook` knows
  them by their sender, the timer's label, kept in the variable `bot_state`. A person's `tick`
  has no sender and goes to `on_message`. What the timer says when it ends goes to the bot
  (it is started while the script reads), never to the starter.
- **The timer is not cancelled alone.** Models (batch 8 of the stories) took the timer for a
  stray job in `jobs()` and cancelled it; `cancel` tells no one, so the bot never ticked again.
  `jobs()` lists a timer as `job:Q:1 (timer of the bot job:P:N: cancel the bot, not this)`, and
  `cancel` of a timer whose bot is open is refused from any cursor but the bot's own, naming
  the bot (the bot cancels its own when it replaces it). A job is a timer when it runs the
  timer's source for the cursor it reports to (`timer_of`). A timer that ends any other way
  (aborted, halted) reports to its bot, which starts another and tells the starter which took
  over.
- **State is top-level variables.** A def is kept as its source and made again for each
  firing, so an attribute set on `on_message` or `every` is gone at the next; a top-level
  variable set with `global` in them, or a list or dict they change, is kept (section 2).
- **Ticks that wait are one call.** A firing calls `every` at most once, however many ticks
  wait; a cursor runs one firing at a time, so `every` never overlaps itself, and a firing that
  outlasts `rate` costs one call, not one per tick. `rate` is the timer's sleep: calls are at
  least `rate` apart on average, not measured from the end of the last call.
- **Who hears what is started.** With `on_message`, the bot reads (`job_can_read`): what its
  functions start reports to it and comes to `on_message` with its sender. A watcher has nothing
  to hear with: what `every` starts reports to the starter, as a job's does. The `code` tool's
  text shows the order as one line, `Bot(on_message=report)` then `agent(task=t,
  background=True)` per task, each answer one `report(m)`: in batch 10 (TQ-06) models started
  the agents before `Bot` although the text said not to, and their answers went to the
  starter (a test holds the example true).
- **Results, by sender.** A result of what the bot started comes to `on_message` with `sender`
  its job's label and `text` the notice without its `[job:P:N] ` (section 2): for an agent,
  `agent finished:`, `agent:P:K answered:` and the answer (`agent failed:` and the error). In
  batch 11 (B-02) a secretary keyed its answers on what `agent(..., background=True)` returned,
  a sentence that starts with the label (`job:P:N started on cursor C. ...`), and kept the
  whole text. The `code` tool's text and `help(Bot)` say to key on `m["sender"]` and take the
  answer with `m["text"].split("answered:\n", 1)[-1]` (a test holds
  both true).
- **Ending.** `cancel` of the bot closes its cursor; the timer's next send fails and it ends,
  within `rate`, with a notice to the clients (its starter, the bot, is closed), and no message
  to anyone. A tick already sent when the bot closes is dropped with the cursor's items. From
  the moment `cancel` starts closing a job's cursor it takes no message: `send` to it fails as
  to a closed one, and a job it started reports past it. A message turns a cursor's auto-step
  on again, so a bot whose firings outlast `rate` (a loaded machine, `rate=0.01`) took each
  tick that came during the close, fired again, and never rested; the close waits for a rest,
  so the cancel never ended, and a firing it cut off ran again from the state before it.
- **A restart.** It cuts the timer's call off and nothing steps it again (D36 §3). `CodeMode`'s
  `start` sends each bot `Bot` made a message from `code`; `bot_hook` then cancels the timer
  that was cut off and starts another. `bot_state` and the functions' variables are the hook's
  state, kept as section 2 says. A timer that ends while its bot runs is replaced the same way,
  and the starter is told which took over.
- **Failures.** A function that raises fails the firing: the starter reads `[job:P:N] a hook
  failed; the bot is still running:` (true of every bot, section 3) and `on_message (f) failed:
  Type: message (line N of f: the line)`. A firing whose messages fail on several calls names
  the first and counts the rest. **The third firing in a row that fails ends the bot**: its
  timer is cancelled, the ticks waiting are dropped, `bot_hook` is removed, and the starter reads
  the job's result, `the bot is over: 3 firings in a row failed; the last: ...`. A firing that
  succeeds starts the count again. So a function that fails on every tick costs two reports and
  an end, not a report per tick. A `ToolError` is reported as one. In batch 11 (B-08) watchers
  wrapped `every` in `except ToolError: return`, which hid every failure: the `code` tool's text
  and `help(Bot)` say that an error is sent to the starter and ends the bot only on the third
  in a row, so not to catch it.
- **Refused.** `Bot` in a script that is not a background job raises `a bot runs in the
  background: code(source, background=True)` (`pre_sample` there installs a hook on the
  model's own cursor, section 1; a timer there has no bot to tick). Missing or extra arguments
  raise `TypeError` saying what to write; a second `Bot` in one bot raises `ValueError`.

## Consequences

- A hook that sends to its own cursor, or two bots that answer each other, loop until
  cancelled. Each round is a step: `step_limit` does not bound it (input restarts its count).
- A hook on a model's own cursor runs before the model on every message, a person's too.
- A bot's replies are nodes on its walk; a bot that lives long has a long walk. Nothing compacts
  it. A `Bot` with `every` writes a firing per tick (a message, the call, its result, the reply)
  and its timer two logged calls per tick, so `rate` sets how fast both grow.
- A script cannot see, remove or reorder other extensions' hooks: those are the config's.

## Not decided


- Other hook points for a script (`pre_input` to drop or rewrite a message before it is
  written, `pre_tool`, `post_step`): none was needed for the secretary.
- Changing a bot's hooks from outside it. Today: send it a message its hook understands, or
  cancel it and start another.
- A structured sender on the node itself, in place of the `[sender] ` its text begins with.
