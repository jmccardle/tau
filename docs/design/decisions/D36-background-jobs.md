# D36: Background jobs (`tool_arguments`, programmed cursors, and the `jobs` built-in)

**Status:** proposed 2026-12-08; built on branch `code-mode` as a proof of concept, awaiting
review. Builds on D35 (`ToolCaller`, `code`). Replaces the plan.md "Later" line for background
tools (0.15's `background.py`).
Companion: the guide, `docs/guide/built-ins.md` ("Run a tool in the background").

## Context

A model that starts a long build waits for it, and can do nothing else in that reply. 0.15
answered with a wrapper extension that owned a task, a handle namespace, a delivery route and a
cancellation story of its own. In 0.18 a cursor already is all four: it runs calls, it has a
label, another cursor can be sent a message, and it can be aborted.

John's proposal, 2026-12-08: "background tools as a subagent. Make another cursor, give it a
synthetic message to run the tool in its foreground, give it a post_result hook action to put the
tool result in the caller's inbox. What it requires is a cursor that has a state machine or code
definition rather than an LLM call." And: "consider `background` as a harness-injected boolean arg
on all tools, including in code mode."

## Decision

### 1. `tool_arguments`: an extension adds an argument to every tool

An extension may have `tool_arguments`, a mapping from an argument's name to its JSON Schema. Each
is shown to the model as one more optional property of every tool but the extension's own, when
the tools are assembled. Nothing else changes: a call that names the argument reaches the
extension's `pre_tool` hook with it in `args_raw`, and that hook takes it out before the tool
checks its arguments (a hook may rewrite `args_raw`, as before).

- A tool that already has an argument of that name, and two extensions adding one name, are a
  `DefinitionError` when the driver is built.
- A function tool is shown with it in its own schema; any other `Tool` (a base tool, an MCP
  server's) is wrapped in one that differs only in `parameters`.
- In a script (D35) the argument is a keyword of the tool's function, because a script's call
  runs the same `pre_tool` hooks: `bash("make", background=True)`.

This is in the tool assembly (`tau._tools`), not in core and not on the wire.

### 2. A programmed cursor

`pre_sample` could already answer a sample with a reply, a tool batch included, with no model
call (model.md §7). A **programmed cursor** is a cursor for which an extension always does. It
is not a new kind of cursor: every hook, guard, client view and command treats it as any other.
**Proposed, 2026-12-10 and 2026-12-11 (D39 §4), pending John.** A programmed cursor is the
cursor that carries the extension's label (`job:P:N`). The node that records its program is on
its reference walk, above its configuration branch (D39 §1), and the extension reads what to run
from the cursor's **reference walk**, never from where it stands. Standing on that node makes no cursor a
programmed one. Core saves the label (`Record::Label`) and the reference (`Record::Reference`),
and the node is in the tree, so a reload joins them again with no state in the extension (I7).

### 3. A job

`Jobs.pre_tool` (order 100, after the guards) reads `background`. For `true`:

1. it appends a **`job`** node (`Custom`) holding the tool, the arguments, the cursor that asked,
   and a label, under the **parent of the reply that made the call**, beside that reply
   (proposed 2026-12-11, John, pending his review of this text: the job hangs where the
   conversation caused it, not under the session's prefix). Not under the reply itself: its calls
   have no results yet, and a line with an unanswered call cannot be sampled. So the tree reads
   `prompting message -> calling reply -> results ...` and beside it `prompting message -> job ->
   the job's line`. `derived_from` is the batch's node. A job started by a job, by a bot's hook
   (the hook's drafted `code` call is the reply), or by a cursor that was moved hangs under the
   parent of the reply that started it, wherever that is. What follows from the place: the job's
   line inherits the model and options in force there by the ordinary walk (so a session that
   started with no model and had `/model` run is no special case), a cursor put on the job's
   line is sent the conversation that led to the job, and a script of the job that reads
   `walk()` sees that conversation, then the `job` node and the message that made the job step.
   `receive()` and a bot's hook read only what is sent after the `job` node. The node also
   records `state`, the `code_state` node the job's script starts from (proposed 2026-12-11,
   pending John; D35 §4): the one the reply's node has when the call takes its turn, which is
   what the reply's earlier `code` calls left, else the line's latest, `null` for none. A job of
   another tool records it too, for a script later run on its line. And it records **`reach`**
   (amended 2026-12-13; *Proposed, pending John*; D35 §1): the tools the code that
   made the call could call (`CallDraft.reach`): the offer of the sample that made the reply,
   or, for a job started by a hook's firing or another job's script, that script's reach. It
   is a list only when that offer was narrowed (a `pre_sample` hook chose it); otherwise the node
   records none, and the job reaches every tool, one registered after it started too. The
   reply `pre_sample` drafts for the job's call carries it as `meta.offered`, so the driver
   checks the call and gives its tools (a `code` script among them) a `ToolCaller` of no more,
   on its first run and on a run after a restart alike. A `job` node written before has no
   `reach`, and its job reaches every tool, as it did;
2. it opens a cursor on that node, labels it `job:P:N` (as an agent is `agent:P:N`), sets its
   reference to an unset `Config` it hangs under the node, beside the job's line (proposed, D39
   §1 and §4: the job's configuration branch starts there and names no config, and its line stays
   configured), and sends it one message;
3. it answers the call at once: `job:0:1 started. ...`.

The job's cursor steps. `pre_sample` finds the `job` node on its reference walk and answers its
first sample with a batch of that one call, authored by the extension. It also appends a
**`job_called`** node under the job's reference and moves the reference to it (proposed; one per
job, not a value, D39 §1): that
is how a later sample knows the call was made, wherever the cursor stands. The call runs as a
model's does: `pre_tool` (the guards judge it again, and ask on the job's cursor), the tool,
`pre_result`, progress, a `Results` node on the cursor's walk. In `post_step`, for a step whose
last node answers the job's own call (or a bot's hook, D37), the extension:

- hangs a **`job_done`** node beside the `job` node, with the message;
- sends the message (`[job:0:1] bash finished:` and the text, or `failed:` and the error) to the
  cursor that asked, which reads it at its next step, or wakes and answers if it is at rest. If
  that cursor is closed, every client is told instead;
- turns the job's auto-step off and has the cursor closed once it rests.

**Proposed, 2026-12-10, reworked 2026-12-11 onto D39, pending John** (it replaces the wording
proposed 2026-12-09, under which any other cursor on a job's line was a "copy" and was halted,
and that of 2026-12-10, under which the job's cursor moved off its line ran nothing). **A job is
the cursor carrying its label; what it runs is read from the `job` node on its reference walk.
Other cursors, on that line or anywhere, are ordinary cursors.** A cursor can be moved onto any
node, so where a cursor stands says nothing about what it is:

- **The labelled cursor** is answered by the hook and never reaches a model, wherever it
  stands. Only its step can end the job: write `job_done`, report, close.
- **A cursor without the label on a job's line** (a client's "branch here", `open(at)`, the
  user's own cursor moved there) is left alone by `Jobs`: a message is answered by its model, and
  nothing it does writes `job_done`, reports, or is listed by `jobs()`. This holds while the job
  runs and after it is over.
- **The labelled cursor moved to another line** goes on working there: a message to it is
  written where it stands and answered by the job (a bot's hook, D37; a one-shot job that has
  made its call is halted, as it is on its line, which ends it). `jobs()` lists it and `cancel`
  ends it, because both go by the label.
- **The label moved** with `set_label` makes the cursor it lands on the job only with a
  reference whose walk holds the `job` node: one without is halted, saying so. Given the `job`
  node itself (no `job_called` after it), it makes the call, a second time; given the old
  cursor's reference, it has made it. The cursor that lost the label is ordinary from then on: its
  running call finishes, reports nothing, and it stays open.
- **A step that ends where a moved cursor was put** (core runs one when a cursor is moved onto a
  `Results` node) answers none of the job's calls; `post_step` reads only a last node that
  answers the job's own call (`job<N>`) or a hook's, so it ends nothing.
- **A bare step on the job's unanswered batch** by another cursor runs the call again. That is
  core's rule for any cursor standing on a batch with no results, on any line; `Jobs` takes no
  part, so that run ends nothing of the job's.

A script's hooks (D37) follow the same rule (D39 §4): they are on the cursor's reference walk, so
a cursor on a bot's line does not run the bot's hooks, and a bot that is moved keeps them
(`tests/behavior/test_jobs_identity.py`).

- **What a job starts reports past it.** A job's label is `job:P:N` for the cursor `P` it
  reports to, which is `reply_to` of the call that started it (`tau._parents`): the calling
  cursor if it can read a message, else that cursor's own parent. A cursor with a model can
  read; a job cannot, unless its script says so (D37). So in `agent(1) -> job(2) -> job(3) ->
  agent(4)` cursors 2, 3 and 4 all have parent 1: results and `send` go to the cursor that can
  act on them, with no forwarding. `Agents` labels with the same rule.
- **What a job was sent and never read** (D37's `receive`) is sent on to its parent when it
  ends, before its result.
- **A guard that refuses on the calling cursor** stops the hooks there, so no job starts.
- **Esc on the cursor that asked does not end its jobs.** `cancel(job)` does (it closes the job's
  cursor, then marks the job over: its last step reports nothing, and nothing of it is written
  after its `job_done`), and so does aborting the job's own cursor from a client.
  **Proposed 2026-12-13, pending John:** at rest too. A running job's abort ends its step, whose
  `post_step` reports `[job:P:N] TOOL was aborted`. A job at rest (a bot between firings, or a job
  a restart cut off) has no step to end, and core does nothing for its abort but turn auto-step
  off; `Jobs.on_abort` (D32 §4, a lifecycle hook) runs once the aborted cursor is at rest and
  ends a job that is not over as `cancel` does (the same path: its cursor closed first, so its
  last step reports nothing, then its `job_done`), with a bot's timer before it (`[job:Q:1]
  cancelled: its bot job:P:N was aborted`), and sends the starter `[job:P:N] TOOL was aborted`
  (told to the clients if the starter is closed). A running job's `on_abort` finds it over and
  adds nothing. (Sandbox batch 13: a resting bot ignored the abort; TQ-17, TQ-14.)
- **A restart** cuts a running call off; the job's cursor comes back at rest with its batch
  unanswered and no `job_done`. `jobs()` shows it as unfinished. Nothing restarts it.

### 4. A job that is a script

`code(source, background=true)` needs nothing more: the job's one call is `code`, and the script
runs on the job's cursor for as long as it likes, calling tools through their hooks, with no
model call. Two tools make it a monitor:

- `sleep(seconds)` waits;
- `send(text)` sends the job's parent (section 5) a message now, and the script goes on.

**Proposed 2026-12-11 (John), pending his review of this text:** the script starts from the state
its `job` node recorded when the call took its turn (D35 §4: the `code` calls of a reply run in
the order it lists them, and a background one takes its turn to start), so it has the asking
branch's variables and definitions as they were then, whatever the reply's later calls do; a
restart that steps the job again starts it from the same state. The `job` node is still
`derived_from` the batch that asked, so its `recall` finds that branch's nodes. What it leaves is
saved on its own line, which the asking branch's lineage never reaches: a job hands back text,
not variables.

### 5. The tools

`jobs()` lists each job not over: label, running or at rest, who started it, and what it runs (a
script's source, cut to one line). It and `cancel` find a job by its label, wherever the cursor
that carries it is. `cancel(job)` ends that job alone: what it started reports past it (section
3) and keeps running, and the tool's description says so. `sleep(seconds)`.

`send(text, to)` sends a message to another cursor: a `User` message authored by `jobs`, begun
with the sender's name (`[job:0:1]`, `[agent:0:1]`, or `[cursor 2]`), which wakes the receiver.
`to` is a cursor's number; left out, it is the sender's **parent**: the cursor that started it,
read from its label `kind:P:N` (`tau._parents`), which `Agents` and `Jobs` both set. So a job
and a sub-agent report the same way, and a script reads the same number as the variable
`parent` (`None` on a cursor nothing started). `send` fails, naming the open cursors, when the
cursor has no parent and names no `to`, and when the target is not open: the error is about the
target, not about who may call the tool. A send to the sender itself names the jobs and agents
labelled with its number (`job:0:1 is cursor 1`): that number is the label's P, not a cursor.

## Consequences

- Off by default. On, every other tool's schema carries one boolean and its description, in
  every request.
- A call asked for with `ask` in permissions is asked about twice: on the calling cursor, then
  on the job's. "Always" the first time saves the second.
- A model can start a loop that never ends and costs no tokens. It could already do that in
  `bash`; a job is at least listed, shown to clients as a cursor, and cancellable. Nothing bounds
  how many run.
- A job's whole work is one tool call in one step, so `step_limit` does not bound it, and a
  restart loses it.
- `code`'s `seconds` (a script's own time, not its waits) still applies to a background script.
- Parallel calls in a script: `[bash(c, background=True) for c in commands]` starts them all;
  their results come as messages, not as values.

## Not decided

D37 builds on this: a job whose script installs a hook stays and receives (a **bot**), which is
how a job starts jobs and joins their results.


- Waiting for a job from a script (`wait(job)` returning its answer as a value), which is what a
  fan-out of sub-agents with a join needs.
- A program of more than one step: a cursor whose `pre_sample` runs a saved function over its
  walk, so each tick is a step, a restart resumes it, and `step_limit` bounds it. It needs a
  timer (an item added later), which core does not have and an extension can.
- Labels as addresses for `send` (it takes a cursor's number), and whether `send` belongs to
  `jobs` or to an extension of its own: a sub-agent has it only where `jobs` is on.
- Whether Esc on the asking cursor should end its jobs, as it ends its agents.
