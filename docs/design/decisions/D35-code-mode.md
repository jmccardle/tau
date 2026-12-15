# D35: Code mode (`ToolCaller`, and the `code` built-in)

**Status:** proposed 2026-12-07; built on branch `code-mode` as a proof of concept, awaiting
review. Amends model.md §7 (a tool can now run a tool: "run a tool outside any step" is built
for the case of a running tool) and D24 §1 (a built-in that is off by default, `code`).
Companion: the guide, `docs/guide/built-ins.md` ("Let the model write a script over its tools").

## Context

A model that needs the output of one tool as the input of another pays for it twice: the text
comes back into its context, and it writes the text out again. A model that starts five sub-agents
with one shared preamble writes the preamble five times. Both are the harness making the model a
courier.

Three things were wanted, small enough to test:

- **slots**: text kept in the tree, outside the conversation, named by a node id;
- **composition**: `store(bash("ls -la"))`, one tool's answer going to another without passing
  through the model;
- **search**: finding earlier nodes by their words.

Constraints: "leave it to an extension" (core gets one new ability, not a feature); I1 (nothing
reaches the model that the tree does not hold) and I7 (a reload is a replay: state that matters
is in the tree); the guards (`permissions`, `bash_guard`, plan mode) must judge a script's calls as
they judge the model's.

## Decision

### 1. `ToolCaller`: a tool can call the step's other tools

A tool made from a function takes a `ToolCaller` by annotation, as it takes a `Progress`. Calling
it with a tool's name and its arguments as JSON text runs that tool as the driver runs a call of
the batch: the "not offered" check, `pre_tool` hooks, the tool, `pre_result` hooks, the image rule.
It returns the outcome to the calling tool.

- **What it can call**: the tools the sample that made the running call was offered, the running
  tool among them (amended 2026-12-08: leaving it out was a precaution, and it stopped a
  script starting a script in the background; a tool that calls itself without end is its own
  fault, as a function that does is). Anything else answers `tool not offered: X` or `unknown tool: X`, as it
  would for the model.
- **The scripts no sample made** (amended 2026-12-13; *Proposed, pending John*). A hook's firing (D37 §2) and a job's call (D36 §3) are replies an extension drafted:
  no sample was offered anything, and until now their `ToolCaller` got every tool, so a cursor
  offered only `code` could install a hook that ran `bash`. Each now has a **reach**: the offer
  of the cursor that installed the hook or started the job, captured then and kept in the tree
  (the hook group's `reach`, the `job` node's `reach`). Only an offer a `pre_sample` hook
  narrowed is kept as a list of names; an offer nothing narrowed is kept as none, which means
  every tool, so a tool registered later (an MCP server's that connects after the install) is
  reached too, as the cursor itself would be offered it (amended 2026-12-14: a list of the
  names there were at the install left such a tool out). A firing calls only its group's reach
  (`ToolCaller.within`); a job's call is made by a reply whose `meta.offered` is the job's reach,
  so the driver checks it and gives its tools a caller of no more, as for a model's reply. A
  call outside the reach answers `tool not offered: X`; in a script, a tool outside it is not a
  function, as in a model's script: a `NameError` whose message adds `tool not offered: X`. What
  the code that made a call reaches is `CallDraft.reach` (`Jobs` records it on the `job` node).
- **What existing hooks and jobs lose** (same amendment). A hook or job installed or started
  after this loses every tool its installing cursor was not offered then: a hook installed by a
  cursor narrowed to `code` no longer runs `bash`; a job or bot a sub-agent starts no longer
  reaches `agent` (a sub-agent is offered every tool but `agent`), so agents no longer nest
  through jobs; a bot started where `sleep` or `send` was not offered cannot run its timer or
  `send`. A cursor offered more later does not widen a hook installed earlier: installing it
  again does. Unchanged: a model's own `code` calls, every cursor whose offer no hook narrows
  (its hooks and jobs reach every tool, one registered after they were made too), and sessions written before (their
  groups, `job` nodes and replies have no record, and reach every tool).
- **The offer is in the tree** (same amendment, *Proposed, pending John*). Each reply a sample
  made records, in its `meta`, the tools that sample was offered (`offered`), when a `pre_sample`
  hook chose them (a sample offered every tool records none, which means every tool); a batch is checked
  against what its reply records, not a list in the driver's memory, so a batch pending at a
  restart is checked as it would have been before it. A reply that records none (written before
  this, or an extension's draft that records none) is not checked, as before: nothing is guessed.
- **Call ids**: the running call's id, `/`, and a count from 1 (`c1/1`). Extensions key state by
  node and call id; these cannot collide with a model's.
- **Asking**: a hook's `ask` works, because the running call is a live effect and questions
  belong to the cursor.
- **Abort**: aborting the running call aborts the call within; a caller used after that answers
  `Interrupted`.
- **Progress**: shown as the running call's.
- **Nothing is written.** Core takes an outcome only for a call of its batch (I4), a `Results`
  node appended by hand would make the cursor sample, and a provider refuses one that matches no
  batch. What a caller records, and where, is its own business.
- A command cannot take one: it is not a call of a batch.
- The handle of an extension's `start` cannot: with no step running there is no cursor to ask on
  and none to show progress to. Work on a timer wakes a cursor and runs in its step.

The whole of it is `CallRun` (the class that already runs one call) making another `CallRun`. No
change to core, to the wire, or to the handles.

### 2. `code`: a script over the tools

`code(source)` runs Python with `exec`, in the driver's process, on a worker thread. In it:

- each tool the `ToolCaller` can call is a **function** of the same name; its arguments are the
  tool's, by keyword or by position: the required ones in the order `required` lists them, then
  the others in the order its schema lists them (a schema's properties may be sorted by name, as
  the base tools' are: `read("x.txt")` is `read(path="x.txt")`; this order proposed
  2026-12-13, pending John); it returns the tool's text and raises
  `ToolError` for an error. The script is synchronous: the function waits on the loop for it;
- `store(text)` returns an `int` and `slots[id]` a node's text; where the `recall` tool (D38)
  is offered, `recall(query, scope, limit)` returns a list of node ids;
  `slots[id]` reads any node of the tree, on any branch and any cursor's, so every id
  `recall` finds is read by it. `id in slots` asks for that one node, and `slots` cannot be
  listed (`TypeError` naming `walk()`): without `__contains__`, Python's `in` read node 0,
  1, 2, ... and stopped at the first id past the tree's end with `KeyError: 'no node N'`,
  which a watcher of batch 10 (TQ-17) hit 25 times (proposed 2026-12-13, pending John);
- `walk()` is the cursor's walk up to the reply that called the script, and `walk(id)` the walk
  to any node: a list of dicts `{id, kind, by, text, sender, calls}`, oldest first. Plain values, so a
  script can keep them;
- `parent` is the number of the cursor that started this one as a job or a sub-agent (D36 §5),
  `None` if none did;
- the builtins are a reduced set (what composes values; no `open`, `eval`, `exec`, `input`), and
  `import` finds seven modules (`collections`, `functools`, `itertools`, `json`, `math`, `re`,
  `textwrap`).

**Tools whose names a script has for something else.** Every tool is `tools["name"]`, and
`tools.name` for an identifier. A tool is also a bare function when its name is free: not a
module (`collections`, `functools`, `itertools`, `json`, `math`, `re`, `textwrap`), not a builtin of
the script (read from its `__builtins__`: `print`, `len`, `sorted`, the exception classes, ...), not
a helper (`tools`, `store`, `slots`, `walk`, `messages`, `pre_sample`, `receive`, `unhook`, `help`,
`ToolError`, `parent`, `job_can_read`) and an identifier (`my-tool` is not). Helpers, modules and
builtins keep their names; the tool is reachable only as `tools.name`. One bad name does not
disable `code`, and is not silent: the first `code` call of a cursor adds a line naming each such
tool and why, and the `code` description says every tool is also `tools.name`. Because a bare `walk()` would silently run the helper, every script is also parsed (`ast`) before
it runs, and one that reads a shadowed name bare, as a call or a reference, is run anyway and
answered with a line per name: ``[note: `walk` here is the script's helper; the tool named walk
is tools.walk]``. `tools.walk` and `tools["walk"]` are not bare reads. Limits: scopes are not told
apart, so a name the script binds anywhere (assignment, `def`, parameter, import, ...) is
not reported; names built at run time (`globals()`, `getattr`) and scripts that do not parse
are not examined (a `SyntaxError` is reported by running them). The set is computed
from the namespace the call builds, so it cannot drift from it. `recall` (the script's `recall`
wraps the tool, D38) and `store` (`CodeMode`'s own tool, left out of `tools`: the script's `store`
is that same operation) are not in it.

`code` is among the functions, for the background only: `code(source, background=True)` (D36)
starts a job. A script does not run a script within itself; that call is an error saying so.

**The reduced namespace is not a wall.** Python has ways around it, and a script runs with the
driver's authority. Its purpose is that a script's work goes through the tools, where it is
guarded and logged. Code mode is off by default and belongs where running the model's code is
acceptable: a container.

The call answers as any tool does: what the script printed, then the value of its last
expression, then a line for each thing it could not keep. An exception is the call's error, with
its line.

A run is watched line by line (`sys.settrace` on the worker thread): an abort stops it at its
next line, and so does running past `seconds` of its own time (waiting for a tool is not
counted). A long call into C, or a loop that catches everything, cannot be stopped this way.

### 3. The log: beside the reply, not on the walk

Everything a script does is written as `Custom` nodes hung under the `Assistant` node that called
`code`, beside the `Results` node the call answers into:

- a **`code_call`** node per call, in order, each under the last: the tool, its arguments, what
  it answered;
- a **`slot`** node for each text stored, in the same line;
- one **`code_state`** node (section 4), directly under the `Assistant` node.

None is on the walk, so none is ever sent (I1) and none decides what the cursor does next.
Clients receive them as they are appended, as they do every node.

A **slot** is read by node id, and a node of a session is readable from every branch for ever. So
a slot cannot be lost by compaction or prune, and a branch cannot read a wrong one: no rule about
what a rewrite carries forward is needed for them.

`store` of a tool's answer returns the id of the `code_call` node that already holds it, so
`store(bash("ls"))` writes the text once.

### 4. What a script leaves: a state per call, in the tree

After each `code` call the namespace is saved in a `code_state` node. The next call starts from
the nearest one in its **lineage**: its walk, then the walks its nodes were made from
(`derived_from`, `copied_from`), nearest first. A `job` node on the way ends the search: the job
recorded the state its line's scripts start from when it took its turn to start (below; proposed
2026-12-11, pending John).

- There is no copy "when a cursor branches", because there is no such moment: a branch is a
  cursor standing on an earlier node. Looking up from where the cursor stands gives a cursor that
  went back, and a second cursor opened earlier, the variables of that node, never of a future it
  is not on. A sub-agent, which starts under the prefix, starts clean.
- Following `derived_from` and `copied_from` gives a compacted or pruned line the variables of
  the line it was made from.
- It is in the tree, so it survives a reload (I7) and needs no replay of earlier scripts.
- **Proposed, 2026-12-13, pending John:** a call whose namespace, saved, equals the state it
  started from (that state restored and saved again, as a firing compares, D37 §2) writes no
  `code_state`: the next call finds the same state where it was. A call that installs a hook
  still writes one (D37 §1). Before, every call that left anything wrote its whole state, and a
  tree of jobs that only read their starter's variables wrote a copy of them per job: a story run
  (TQ-14) logged 845 states, 124 MB of a 128 MB log; in another, 336 of 389 states were copies.

A state is **definitions** and **variables**:

- a top-level `def` or `class` is kept as source and run again in the new namespace. A copied
  function would read its globals from the namespace it was defined in, and so another branch's;
- everything else is one pickle. What the script defined, and what it was given (a tool function,
  a module), is saved by name, so an instance of a script's own class is kept, and so is
  `loud = bash`;
- what cannot be pickled is dropped and the call says which name and why. This is the rule
  against a script holding a socket or a connection from one call to the next, enforced by the
  mechanism: such a thing does not pickle. Connections belong behind a tool;
- variables over `state_bytes` are not kept, and the call says so.

Reading a state unpickles it with an allowlist of classes (the builtin types, four `collections`
types, compiled patterns): a session file from elsewhere cannot name anything else.

**Proposed, 2026-12-11 (John), pending his review of this text:** the `code` calls of one reply
run one at a time, **in the order the reply lists them**, each from the state the one before it
left, as a notebook's cells do. Other tools of the batch are unaffected. (Before, they ran "in
turn, in the order they start": the batch's calls start together, and a guard that held the first
let the second run first.) `CodeMode`'s `pre_tool` hook, ordered before every other (-1000), holds
a `code` call until each earlier `code` call of its reply has ended its turn: at its `pre_result`,
or when the call ends any other way. A `code(..., background=true)` call takes its turn only to
start: when its turn comes, `Jobs` records on the `job` node the `code_state` the reply's node has
then (what the reply's earlier `code` calls left, else the line's latest; `null` when there is
none, and the job's script starts empty), and the next `code` call of the reply goes on while the
job runs. The job's script, and a restart that steps it again, restore that recorded state, never
one found at run time. A `job` node written before this has no `state` and reads as `null`.

**Proposed, 2026-12-11 (D39 §4, D37 §1 and §2), pending John:** a script's hooks keep a state of
their own. A call that installs a hook names the `code_state` it left (written even if it is
empty), and the hooks run from it, not from the line. A hook's call (a firing) writes no
`code_state` under its `Assistant` node: what it changes is written on the cursor's reference
walk, so this section's lookup on the line never finds it.

### 5. `recall`: search by words

Replaced by D38 (2026-12-08): the search is `Tree.search` in core, the tool is the built-in
`Recall`, and a slot or a logged call is read by its id and no longer found by its words.

## Consequences

- One new public name for the mechanism (`ToolCaller`), one for the built-in (`CodeMode`).
- `permissions`, `bash_guard` and any other tool hook apply to a script's calls with no change.
  They also see the `code` call itself, with the source as its argument.
- A tool list narrowed in `pre_sample` narrows what a script can call. Hiding a tool's schema
  from the model while leaving it callable from a script (to save context) is not possible yet:
  it needs "offered" and "callable" to be two sets. Not decided here.
- Each `code` call that changes its namespace writes its whole state (one that changes nothing
  writes none, §4). A session with many such calls and large variables grows (D14);
  `state_bytes` bounds one state, nothing bounds their sum.
- Calls within a script run one after another. A script that starts five sub-agents saves the
  preamble and loses the parallelism. A helper that runs several at once is the next step.

## Not decided

- Whether a cursor hook may take a `ToolCaller` (model.md §7: a hook's writes trigger no hooks on
  its own step).
- Images: a script reads text; an image a tool answers is counted in the log and not kept.
- A kernel in its own process (real isolation, a stoppable run) in place of `exec` on a thread.
