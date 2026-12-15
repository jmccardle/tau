# Glossary

Status: **accepted (Phase 1 closed 2026-10-27).** Rule 2: no type, field, or module-level
concept exists without an entry here. One term, one meaning.

Each entry gives the identifier (Rust in `tau_core`, Python in `tau`),
the τ 0.15 terms it **retires**, and a short definition. Rust names marked
*spike* exist in `crates/tau-core/src/{tree,step}.rs`; others are proposals.
Behavior is specified in `model.md`; this file only says what words mean.

## The tree

### node
*spike* `Node`, `NodeId` · retires entry, side entry, finalize

One immutable record: `{id, parent?, time, by, body, delivers}`, plus
`copied_from` and `derived_from` (not yet spiked), and `typed` (a `User` node's typed line). Written
once (I2).

### body
*spike* `Body` · retires entry type, `customType`

What a node holds, one of: `System`, `User { text, images }`, `Assistant { parts, stop }`,
`Results`, `Config`, `Custom { kind, data }`. The first four are
**message-bearing**; `Config` and `Custom` never reach the model (Q3). A `User`'s `images` (D31)
follow its text, empty for most; it encodes as before (`{"User": "text"}`) when it has none, else
`{"User": {"text", "images"}}`. **`Body.images`** (core `Body::images`) is every body's images: a
`User`'s, then a `Results`' `Ok` outcomes' in call order; the store, a fork, the counts and the
image check read images only through it.
Known `Custom` kinds: `sample_error` (core, a sample that failed with no
output); `undo` (an undo marker, D33).

### part
*spike* `Part` · retires content block

One piece of a reply in stream order: `Text`, `Thinking`, or
`Call { id, tool, args_raw }`. Each takes an optional `replay` (see **replay**).
A `Thinking` part may have no text when it has replay data (a redacted block).

### replay
`tau.Replay(provider, data)` · D15 · new

Data only the provider that wrote a part can send back: Anthropic's
`thinking.signature` and `redacted_thinking` data, Gemini's `thoughtSignature` (on text and
on calls). `provider` is the name of the provider that wrote it; `data` is the text of a
JSON object, kept exactly as given: `part.replay.data` is the exact text. Core checks both on
construction and when a log loads (`BadReplay`, a `ValueError`: a provider name that is empty,
blank, or holds a control character; `data` not a strict JSON object, or with a repeated key
at any depth; `NaN` and `Infinity` are not JSON). A logged `replay: null` is refused, as is
any other non-replay, with the reason in the `Undecodable` message. A part's `replay` is `None` unless the provider sets it; logs written before
replay existed load with `None`, and a part without replay is logged exactly as before. The
driver's ordering rule (see **provider, model**) ignores it: a provider learns a signature
only at the end of a block, so it is on the part and on none of its deltas.

### replay_for
`tau.replay_for(part, provider)` (`_protocols.py`) · D15 · new

The replay data a provider may send back for a part, parsed: the JSON object in
`part.replay.data` when the part's replay is tagged with `provider`, else `None`. String
values parse back exactly; numbers and escapes may not re-serialize to the same bytes, so a
provider that needs the exact text reads `part.replay.data`. A non-`Part` raises `TypeError`. A part with another provider's replay is
treated as unsigned (`model.md` §10.4), so no provider repeats the tag check. Data tagged with
the provider's own name that this version cannot understand counts as unsigned too.

### turns (the walk module)
`tau._providers._walk.turns(walk, ...)` · D15 · new

The rules every provider shares (`model.md` §10.5 to §10.7), applied once to a walk:
which nodes count (`Config` and `Custom` do not), which replies are runnable (a batch
with a `Results` right below it), a `Results` that answers no batch becoming a user turn,
a `Results` that does not answer its batch call for call failing the sample, and a stop
note (`length`, `interrupted`, `error`) for calls that cannot run. It returns
`SystemTurn`, `UserTurn`, `AssistantTurn(parts, runnable, note)` and
`ToolResults(results)`, where each `CallResult` is `(id, tool, text, error)` in call
order; a provider maps them to its own wire shapes. `call_markup`, `outcome_markup` and
`stop_note` are the one text markup, and `system_note` (`[system note: <text>]`) is the one
spelling of a `System` node after the walk's start, for a provider whose single system
instruction cannot hold it. Two options cover the rules only some APIs need, so each
provider says whether it asks: `structured` (every provider passes `bool(tools)`: a request that
offers no tools has no batch that can go as calls), and `text_from` (a provider's own rule, given
the turns, naming the index from which batches go as text; Anthropic's manual thinking). A
batch either of them demotes, or one whose call has `args_raw` that is not a JSON object (always
checked; no arguments counting as `{}`; `call_object`, strict JSON, refuses NaN, infinity and lone
surrogates), goes as text (`runnable` false), and its `Results` becomes a
`UserTurn` of `[tool result <id>: <text>]` lines, so a walk the API would refuse never fails
every later sample. `Messages(items_key)` builds the wire messages from the turns: neighbouring
turns of one role merge, a turn with nothing to send leaves none, and `System` turns before any
message are the instruction. The module is private to the package: its shapes may change with
the next provider.

### stop
*spike* `Stop` · retires `stopReason`, `AgentEndReason`

Why a reply ended: `End`, `Tools`, `Length`, `Interrupted`,
`Error`, `Refused`. **`Refused`** (amended 2026-11-12; it was an `End`) is a reply the model or the
provider declined to give: Anthropic's `refusal`, OpenAI's `content_filter`, Gemini's safety and
recitation blocks and a blocked prompt. The provider's raw reason stays in `finish_reason`. As an
`End` it was indistinguishable from an answer unless a frontend knew every provider's strings, so
`tau -p` printed nothing and exited 0 (D22 §6). Only `Tools` makes calls runnable. The provider's own string is
`finish_reason`. Python's `Stop`, `Next`, and `Hook` are not integers:
`Stop.Tools != 1`, because equal-to-an-int with a different hash breaks sets.

### finish_reason
*spike* `Body::Assistant.finish_reason`, `Option<String>` · retires `stop_raw`

The provider's own finish string for a reply, verbatim (`"stop"`,
`"tool_calls"`, ...), kept beside the normalised `stop`. `None` when the
provider sent none: an interrupted reply, a failed sample, a fake.

### meta
*spike* `Body::Assistant.meta`, `Option<String>` · new

What a response carried besides its parts, as the text of a JSON object: for
the OpenAI provider the `model` the server says answered, the response `id`,
`system_fingerprint`, and `usage` (token counts), whichever the stream sent; every hosted
provider and the mock report the normalized `usage` `{input, output}` with `cached` and `written`
when the server reports them (D15, D24 M6), beside its raw fields (`usage_raw`). Opaque to core, like `Config.data`; persisted and replayed
verbatim. On an `Error` reply it holds `error: {message, status?, retry_after?, internal?,
provider?}`, the failed sample's `SampleError`, put there by the driver: `retry_after` only
when finite; `internal: true` and a message of `"<Type>: <msg>"` when the provider raised
something other than a `SampleError`; `provider` is an `error` value the provider's own `meta`
held. A call cut off by the failure is not saved; its raw text is in the message (D15, D1). `None`
when the provider had nothing to report, or the reply was interrupted. The
driver refuses a `Finish` whose `meta` is not a JSON object. D26 T2 adds `sent` (the stamp of
the request, see *Rendered*), `timings` and `server` (llama.cpp, see *drift marker*), and what a
bill says besides counts (Anthropic's `service_tier`, `speed`, `inference_geo` and
`server_tool_use`; OpenAI's `prediction`). D35 §1 (amended 2026-12-13, proposed, pending John) adds
**`offered`**, written by τ rather than the provider: see *meta.offered*.

### meta.offered
`tau._reach` (`OFFERED`, `offered_in`, `with_offered`) · D35 §1 (proposed, pending John) · new

The names of the tools a reply was offered, in the driver's order, in its `meta`: the driver
writes them in each reply a sample made whose offer a `pre_sample` hook chose (a sample offered
every tool records none, which reads the same and leaves most replies as they were), and `Jobs` in the reply it drafts for a job's call (the job's *reach*).
A batch is checked against what its reply records (*tool not offered*), whether the driver that
sampled it is still running or not, and its tools' `ToolCaller`s reach no more. A reply with no
`offered` (one written before the key existed, or one a hook drafted without it, such as a
firing) is not checked: every tool, as before.

### call
*spike* `Part::Call` · retires toolCall block, `BlockedCall`

A part requesting one tool. `id` is the provider's, unique in its node.
`args_raw` is the argument text as produced, never re-serialised. Never a
node of its own.

### batch
a view (`tree::calls`) · new

The calls of an `Assistant` node with `stop == Tools` and at least one call.
Answered by one `Results` node.

### Results
*spike* `Body::Results` · retires toolResult, `Result` (per-call node)

A node answering a batch: one `(call id, outcome, by)` per call, in call
order, written at the join, `by: Tools`. Each outcome's `by` is `Tools` if the
tool ran unedited, else the extension whose `pre_tool` answered it or whose
`pre_result` last edited it (answered in `Answer::CallDone`). Final; another answer is a
sibling (Q10).

### outcome
*spike* `Outcome` · retires `is_error`, `Skipped`

`Ok(value, images)`, `Err(error)`, or `Interrupted` (an abort stopped the call or
kept it from starting; the tool may or may not have run). `images` (D30) is a list of **Image**,
empty by default; only `Ok` carries images. Encoded as before (`{"Ok": "text"}`) when it has none,
else `{"Ok": {"value", "images"}}`.

### Image, BadImage, MissingImage, image directory
`tau.Image` (core `tree::Image`), `tau.BadImage` (a `ValueError`), `tau.MissingImage` (a
`LookupError`) · D30 · new

One image in a tool result: `mime` (`image/png`, `image/jpeg`, `image/gif`, `image/webp`), `sha256`
(lowercase hex of the bytes, its identity; core hashes with its own `tree::sha256`, as `sha2` would bring `libc` into core), `width` and `height` in pixels, and `data`, the bytes
when this process has them, else `None`. `Image(data)` sniffs the format and size from the header
and hashes the bytes; bytes that are none of the four formats raise **BadImage**. Equality and hash
leave `data` out; `Image.from_path(path)` reads a file at once. Core carries the bytes with the
value but never serializes them. The **image
directory** is `images/` in a session's directory: one file per image, named by its `sha256`,
written by `Store::save` before the record that first names it, and replaced when a write carries the bytes of a
file that no longer hashes to its name. A decode refuses a `sha256` that is not 64 lowercase hex
digits. `Tree.image(image)` gives one image its bytes from the session. A node read back from disk has
images without `data`; `Tree.walk(node, images=True)` reads them (the driver samples with it).
**MissingImage** is an image without bytes that the session does not have: refused at the write
that names it, or raised by `walk(images=True)` when the file is gone. D31 puts images in a
`User` node and an `Input` item too (see **body**, **item**); `Tree.image_named(sha256)` is the
image of that name a node or an input of the session holds, with its bytes (what `Client.image`
reads; `MissingImage` for none).

### ImageInput, MAX_INPUT_IMAGES, MAX_INPUT_BYTES, Client.image
`tau.ImageInput(data=None, sha256=None)`, `tau.MAX_INPUT_IMAGES` (20), `tau.MAX_INPUT_BYTES`
(20 MiB), `Client.image(sha256)` · D31 · new

One image a client sends with `input` or `send`: exactly one of `data` (the file's bytes in strict
standard base64) or `sha256` (an image the session already holds: never a path). Checked as it is
made, so wherever the wire's params are decoded: `BadImage` for base64 that is not strict, bytes
that are not a PNG, JPEG, GIF or WebP (the server sniffs them; a client's claims are ignored), or
more than `MAX_INPUT_BYTES`; on the wire that is `InvalidParams`, as is a list of more than
`MAX_INPUT_IMAGES`. `ImageInput.of(bytes)` encodes a file's bytes. Its `repr` shows `<N bytes>`,
never the base64. `Client.image(sha256)` answers an image's bytes as base64, for a client to draw.

### author
*spike* `Author` · retires `source`, `SubmissionSource`

Who wrote a node, or who asked for a move: `Frontend(client)`, `Provider`,
`Tools`, `Core`, `Extension(name)`. Filled in by the driver from the caller,
recorded by core and never used by it for control flow (Q7); extensions and clients may decide by it (attachments expands only a `Frontend`'s draft; a halt notifies only a `Frontend`). A pre hook that edits a draft
leaves its `by` as is; who edited a node is not recorded (accepted gap).

### time
*spike* `Node::time`, `Move::time` · retires `timestamp`

Wall-clock time the driver passed in. Core never reads a clock.

### delivers
*spike* `Node::delivers`, `Draft::delivers` · new

The item ids a node consumed. The only record of consumption: load drops any
item some node delivers.

### copied_from, derived_from
`Node.copied_from`, `Node.derived_from`, `Provenance` (core) · D3, D24 M1 · built (8E-3)

Two optional node ids on a `Node`. **`copied_from`**: the node this one repeats verbatim (a
compaction or prune copy). **`derived_from`**: the node whose walk this one's content was computed
from (a compaction summary derives from the summarizer's reply that it wraps; a pruned reply or a user
message carrying a pruned transcript from the one it replaces). Written once (I2), and a source
must be a node (`NoSuchNode`; nothing is written). A record without them loads as none, so a log
from before they existed loads. Python: `TreeHandle.append(..., copied_from=, derived_from=)` and
`Cursor.write(..., copied_from=, derived_from=)`. `Provenance` is the pair as core's `append_from`
and `write_from` take it. A fork keeps a source that is in the walk it copies, renumbered.

### typed
`Node.typed` (core) · D17 §1a · built (8E-5)

What a person typed, on a `User` node whose text a `pre_input` hook changed (the attachments
extension inlines each `@file`): the node's `body` is what the model saw (I1), `typed` is the line,
for an editor and a title. Set by core when it writes a `User` node that delivers an `Input` item
whose text differs from the node's text, and unset (`None`) when they are equal, so a line no hook
touched stores nothing. Written once (I2). A record without it loads as none, so a log from before
it existed loads, and `VERSION` stays 1 (as for `copied_from`). A node copied or rewritten by
`append` (compaction, prune, a line move) does not carry it. Clients: Ctrl+Z "edit last" puts it in
the editor, so resending attaches each file once; the TUI's transcript and header title and the
session list's `first` show it; the tree screen and `--verbose` show the model's text. Python:
`Node.typed`; wire: an optional `typed` string on `Node`.

### session
*spike* `Session` · retires `AgentSession`, `SessionManager`, catalog

One conversation: a forest of nodes, its cursors, labels, and scratchpad.
Spike fields: `tree`, `at` (cursor → node), `auto`, `items`, `next_item`,
`changes`, `moves`, `outbox`, `notices`. `Session::create(config, system,
time)` writes the root `Config` and a `System` node and opens the first
cursor (Q5). The nodes live in its `Tree`.

### Tree
*spike* `tree::Tree`, `Session::tree`; Python `tau.Tree` (`Session.tree`) · new

The append-only forest of nodes and the reads over it: `node`, `walk`,
`config_at`, `lca`, `children`, `node_count`, `deciding`, plus the private
`push` and `check` (V2) that `Session::append` and replay share. Spike fields:
`nodes`, `configs` (per node, its nearest `Config`), `kids` (per node, its
children). It knows no cursor, label, or scratchpad; `Session::next` and
`Session::deciding` take a cursor and ask `Tree::deciding` about its node.
The Python `Session.tree` is a frozen view that shares the session's lock:
`node`, `walk`, `children`, `len()`, `config_at`, `lca` (the reads that were
on `Session`).
Replay is the free functions `tree::load` and `tree::reconcile`, which
rebuild a `Session` and so stand where `Session::load` and `Session::reconcile` were.

### root, detached root
a view · retires session header, side-completion sessions

A node with no parent; always a `Config`, because it is made only by
`append_root`. Any root after the first is **detached**: one-off work outside
the conversation. Replay refuses a logged root that is not a `Config`
(`BadRecord`). A new session's root is an **unset** `Config` (D39 §2, proposed, pending John):
`Session.create(config, system, now)` writes it, then `config` under it when one is given
(`None`: a session with no model), then the `System`. A session written before that has a root
`Config` with a value, and loads as it was.

### side node
a view · new

A node no cursor's walk passes through. Nothing marks it.

### walk
*spike* `Tree::walk` · retires fold, path, splice

`walk(n)`: the nodes root → … → `n`, inclusive. Nothing spliced or filtered.
Its last node is its **tip**; seen as a path through the tree, it is a
**line**.

### LCA
*spike* `Tree::lca` · new

Lowest common ancestor of two nodes; none across trees.

### append
*spike* `Session::append` · retires `append_at`, write group

Writes a node under any parent without moving any cursor. Checks V2 only (I5).

### append_root
*spike* `Session::append_root`, `Machine::append_root`, `Session.append_root`,
`TreeHandle.append_root` · new

Writes a root `Config` (no parent) without moving any cursor. Takes a `Config`,
not a `Body`, so it has nothing to refuse.

### validate
not yet spiked

V2 (a `Results` node's outcomes, and an `Assistant` node's calls, name distinct
call ids) over a whole walk, for tests. `append` checks each node (`Tree::check`).

### Error
*spike* `tree::Error`

Core's refusals: `NoSuchNode`, `NoSuchCursor`, `Closed` (a call on a closed cursor; Python
`CursorClosed`, a subclass of `NoSuchCursor`), `NoSuchLabel`,
`DuplicateCall` (V2: a `Results` or `Assistant` node naming a call id twice; checked
on every append and write), `BadRecord` (load); a driver's: `WrongAnswer`
(an answer to no job: none is out, it is of another kind, or it
names a call that is not in the batch or already answered; nothing changes); and a frontend call's: `Busy`
(step on a busy cursor); a hook's: `NotInHook` (a hook's
move, write, or auto-step change on a cursor with no cursor hook job out), and
`NoSuchItem` (removing an item not in the scratchpad), and `NotPending` (a
write that delivers an item not pending for that cursor). Each becomes a typed Python exception of the same name in `tau-py`, and so does
each `tau_store::Error` variant except `Io` (the builtin `OSError`, with `errno` and
`strerror` set so CPython picks its subclass, and `filename` the session directory
for `create` and `load`) and `Core` (the
inner error). Each subclasses the closest builtin (`_core.pyi` has them all);
there is no common base class.

## The scratchpad

### scratchpad
*spike* `tree::Scratchpad { items, next_item }`, `Session::scratchpad`,
`Session::items`; Python `CursorState.items` · retires submission queue, steering queue, follow-up queue

A session's persistent, modifiable list of items, off the tree. A
**cursor's scratchpad** is the items addressed to it, oldest first. Anyone
may add, update, or remove any item; adding one wakes its cursor. Closing a cursor removes
its items, in the same sync as the `Close` record.

### item
*spike* `Item`, `ItemId`, `ItemData` · new

`{id, to, data}`. `data` is `Input { by, text, images }` (`by` an *author*; `images`, D31,
omitted from the encoding when empty) or `Extension { name, data }`. Ids are never reused
(`next_item`).

### input
*spike* `ItemData::Input` · new

What gives a cursor a `User` message: a frontend's line (`by` is `Frontend(client)`), or an
extension's `send` (`by` is `Extension(name)`, needing no client). The one item kind core knows.
A client's input may carry images (D31; `Client.input(cursor, text, images)`, see
**ImageInput**): they are held to the image check when they are added and again after the
`pre_input` hooks, and the store writes them to the image directory before the scratchpad that
names them.
The input phase commits it as a `User` node that delivers it, `by` the input's author, and
`pre_input` hooks see that author in `Draft.by`. Core does not check it: authors are recorded only
(Q7), and the handle fills in its own, so an extension cannot claim to be a frontend. A `pre_input`
halt removes the input and notifies only a `Frontend` author; an extension reads the reason from
the step's ending (`await tree.rest(cursor)` returns `Halted(reason)`). D17 §1.

### pending input
a view · new

A cursor's input items not yet delivered or removed.

### changes
*spike* `Session::changes` · new

Per cursor, a counter bumped by `add_item` and nothing else: removing an item
(`remove_item`) or delivering one (`write`) is not a change, and wakes nothing. A
step compares it with the value at its wake (`Step::seen`) to tell whether work
was added to the scratchpad.

### notice
*spike* `Session::notices` · new

A message to one client: `(client, cursor, extension, text)` (D32 §2). Core adds one when a
`pre_input` hook refuses an input: the input's `cursor`, and `extension` the extension whose hook
returned the halt (`Answer.Hooks.halted_by`; `None` for the driver's image rule). The driver drains
them after every change and sends each as an `error` **Notice** to the client it names.
(`cursor.tell` does not go through core: it sends its **Notice** through the driver, to one client
or to all.)

### Answer.Hooks.halted_by
*spike* `Answer::Hooks { halted_by }`; Python `Answer.Hooks(stop, draft, halted_by)` · D32 §2 · new

The extension whose hook returned the halt `stop`, carried to core so the **notice** a halted
input's author gets names it. `None` for a halt that is not a hook's (the image rule after
`pre_input`, D31 §5).

## Position

### cursor
*spike* `CursorId`; `{id, at}` · retires head cursor, acting cursor,
`TURN_CURSOR`, `TurnFrame`

An insertion point. Its only flag is auto-step. It carries no settings and
no queue. A cursor can be **closed** (D17; it was Q12): it keeps its id and its last node, and
leaves `cursors()`.

### at
*spike* `Session::at` · retires leaf, `pre_turn_leaf`

The node a cursor is on: the `to` of its latest move. Always a node (I3).

### open
*spike* `Session::open` · retires `spawn`, `newest`

Creates a cursor at a node with an opening move (no `from`). Opening wakes
it (Q32). `opened_by` is not yet spiked.

### move
*spike* `Move`, `Session::move_to`, `Session::moves` · retires navigate entry

The only way `at` changes, and its record `{cursor, from?, to, by, time}`.
Checks only that `to` is a node. Never looks below `to`.

### write
*spike* `Session::write` · new

Append under `at` and move onto it, as one record; then drop the delivered
items. Every commit, and a hook's `cursor.write`. Core checks the resulting
state: every `delivers` id must be pending for that cursor (else `NotPending`,
nothing written), so a write cannot take another cursor's item. The input
phase's commit delivers what the draft names: a hook that delivers the
offered item itself must also leave the draft `None`, else the commit names a
gone item and `write` refuses it (`NotPending`), failing the step.

### commit
*spike* (in `Step::answer`) · retires the plan's commit

A phase writing its draft with `Session::write`; a draft of `None` (cleared by a
hook) writes nothing, and the step moved no further than the hooks moved it.

### cursor.moves
*spike* `Session::moves_of`, `Step::moves`; Python `CursorState.moves`,
`CursorState.moves_since_step` · new

A cursor's move records; with `since_step=True` (`Step::moves`), only those
since the step woke (Q44).

### go to
not yet spiked · retires `navigate_tree`, `Session.rerun`

A frontend's move. Turns auto-step off and wakes the cursor (Q39). On a busy
cursor: abort, then move once the step rests; a hook that is running
finishes, and an open question is declined.

### re-run
Go to a batch's `Assistant` node and step: the tools phase runs it again and
writes a sibling `Results`.

### branch
a verb · retires fork (in-session), `commit_branch`

Move to a node neither on `walk(at)` nor below it. Going to an ancestor is
**going back**.

### fork
retires `ctx.fork` and other senses

A new session copying `walk(n)` from another. Never inside one session. `Session.fork(node, now,
directory=None)` (core `Session::fork`) is the constructor: it copies `walk(node)` as records in one
call (body, `by` and `time` as they were, parent links rebuilt, `delivers` emptied: item ids belong
to one session), so node *i* of the copy is node *i* of the walk, with one cursor, 0, on the copied
tip, auto-step off. It copies no other branch, cursor, label or pending item. `NoSuchNode` if
`node` is absent. With a `directory` the copy is written with one sync. It works on a loaded
session, a read copy or the live one. See *session catalog*.

### label
*spike* `Session::set_label`, `remove_label`, `label`, `labels_of`,
`Record::Label` · new

A unique string naming one cursor; a cursor may have several. Set, moved,
and removed by **label records** `{label, cursor?}`; setting a label already
on that cursor writes nothing. A label stays on a **closed cursor** as its restart record; it
can be moved off or removed, but not set onto one (`CursorClosed`).

### reference (a cursor's), reference walk
`Session::set_reference`, `reference`, `Record::Reference`, `Machine::set_reference`; Python
`Session.set_reference(cursor, node)`, `Session.reference(cursor)`, `CursorState.reference` ·
D39 §1 · new · proposed

A second node id a cursor may hold beside `at`, or none; none is every cursor's default.
Setting it moves nothing, and moving the cursor leaves it. Set or cleared (`node` `None`) by a
**reference record** `{cursor, node?}`; setting the value it has writes nothing, and the record
needs store version 4. `open` gives a new cursor none, a fork copies none, and a **closed
cursor** keeps its own (readable, as its labels are), but one cannot be set on it
(`CursorClosed`); `NoSuchNode` for a node that is not one, `NoSuchCursor` for a cursor never
opened. A replayed record naming a closed or unopened cursor, or a missing node, is a
`BadRecord`. The **reference walk** is the walk of the reference: what the cursor is (its
program, hooks, tools, config) for an extension that reads it, never sent to a model. Its nodes
above the unset `Config` nearest the reference are events (a `job` node is one); its nodes below
are the cursor's values, its *configuration branch*. Core stores the reference and reads nothing
from it yet.

### configuration branch
`tau._parents.configuration_branch`, `values_of` · D39 §1 · new · proposed, pending John (the
term is provisional)

The part of a cursor's reference walk below the unset `Config` nearest its reference: the
cursor's values (its hooks, its tools, its own settings, whether its script reads), which are
read from it alone. The nodes above that unset `Config` are events. The session's root, an unset
`Config` with no parent, starts none, so a reference on a plain line node, or any reference in a
session written before the root was unset, has none, and the cursor has no values. A cursor
without one that is given a value first gets an unset `Config` at its *place of creation*, and
the value under it (`tau._code_hooks.definition_end`); nothing appends an unset `Config` inside
one. Cursors whose references meet on a node of one branch share that configuration; one that
changes it branches it.

### place of creation
`tau._code_hooks.opened_at`, `first_place` · D39 §1 · new · proposed

Where a cursor began: the node of the move that opened it, where the client, tool or agent that
opened it stood (a job's: its `job` node; an agent's: the calling batch's node); for a cursor no
move opened, the root of its line. A cursor's configuration branch starts there when it has
none.

### value node
`tau._value_nodes` (`value_child`, `stand_on_value`, `equal_child`, `stand_on_settings`, `same_value`) · D39 §1, §3 · new · proposed

A node that holds a setting, not an event: a `Config` (an unset one too) or a `Custom` node an
extension says is a value. Writing one under a node that already has an **equal** child writes
nothing and gives that child. Equal: the same kind of body; for a `Config`, the same settings as
parsed JSON (key order and whitespace do not matter), and an unset `Config` equals only an unset
one; for a `Custom`, the same `kind` and data equal as parsed JSON when both parse, else as text.
A message, a `job` node and a reply are events and are never values. Private to τ: an extension
gets the operation through a command that uses it (`/cursor_model`, `/model`, `/config`) or
through `Cursor.set_model` and `Cursor.set_options`. **`stand_on_settings`** is D39's rule for a
`Config` a cursor writes on its line (proposed 2026-12-12, pending John): nothing where the
settings in force there already say it, else the cursor moves onto an equal `Config` child, else
onto a new one, written canonically. `set_model`, `set_options`, `/model`, `/config`, `router`
and the placing of a cursor's own config all go through it; compaction's summarizer `Config` and
an agent's model `Config` are `value_child`, and a line rewrite reuses its leading settings with
`equal_child` (see *line*). So no node has two equal `Config` children.

### cursor's own config, `/cursor_model`
`tau._builtin` (`place_config`, `cursor_model`, `Tau.pre_sample`) · D39 §3 · new · proposed

The settings of the `Config` nodes on a cursor's configuration branch, merged. Before each sample a hook of the built-in `tau` extension (order -200, ahead of every
guard) puts them on the cursor's line: nothing if adding a node that holds them would leave the
settings in force at `at` as they are (compared kind by kind: `1` is not `true`), else the cursor
moves to an equal `Config` child of its node, else appends one there. The node holds only the
cursor's settings, so the rest of the line's settings still apply. A hook that has already answered the sample
with a draft gets no config.
`/cursor_model MODEL` sets it: a value node `Config` under the cursor's reference (under an unset
`Config` at its place of creation, if it has no configuration branch), and the reference moves
there; the same model again writes nothing. `/cursor_model none` clears its model alone: a value
node `{"model":null}` under the reference, which moves there (nothing where its settings name no
model). `/model` follows the same steps for the line (it is `Cursor.set_model`).

### machine
*spike* `machine::Machine` · new

The session plus every cursor's step: the frontend calls (`input`, `send`,
`step`, `go_to`, `set_auto`, `abort`, `close`, which is refused with `Busy` unless the cursor is at rest (D17)), the extension calls (`open`,
`add_item`, `remove_item`, `append`, `set_label`, `remove_label`, `set_reference`), a hook's
own-cursor calls (`hook_move`, `hook_write`, `hook_set_auto`), and
`next_job`/`answer` per cursor. Each extension call takes `hook: Option<CursorId>`,
the cursor whose hook makes it: it syncs on return unless a cursor hook job
is out for that cursor (then the phase's sync covers it); a frontend or the
driver passes `None`. `abort`, `next_job`, `answer` check the cursor:
`NoSuchCursor`, or `Closed` for a closed one. Holds a busy go-to until its aborted step
rests (`going`). Each frontend call syncs on return.
What `tau-py` exposes; `Session`'s own mutators are for core and tests.
Also `set_label` and `remove_label` (which sync on return), `Machine::loaded(session,
now)` (a machine for a session just opened from a store: load is a wake, so
every cursor starts a step), and the `Session::notices` the Python `take_notices` drains.

### Python session
`tau.Session` (`tau-py`) · new

The machine plus its optional store behind one `Mutex`, so the class is
`frozen` and free-threading safe. `Session.create(config, system, now,
directory=None)` makes one (in memory, or in a directory with a store);
`Session.load(directory)` opens one. Every call takes the lock with the
GIL released; every call that changes the session then gives the store its
queued records before it returns, so Python never saves. An in-memory
session drops them. A failed save is a crash: the call raises the OS error
and the session closes itself (see **close**). Cursor ids are checked
by core: an unknown one is `NoSuchCursor`, a closed one `CursorClosed`. `close_cursor(cursor)` is
the core call (`Busy` unless the cursor is at rest); the waiting is the driver's. The value classes have a `__repr__`
(the Rust `Debug` text).
The calls are the machine's (**machine**). `send(cursor, by, text)` is one
call: the input item and auto-step on under one lock (`input` then
`set_auto(cursor, True)` as two calls can strand the item, see **Input** in
`model.md`). The reads
are `tree` (a **Tree**, the nodes), `cursor(c)` (a **CursorState**, one
cursor), `cursors()` (the open cursors), `closed()` (each closed cursor and its last node, in id order), `label(l)` and `labels()` (the labels),
and `take_notices()` (drains the notices). There is no whole-scratchpad read
(`scratchpad()` repeated every cursor's `items`) and no `dropped()`.

### CursorState
Python `tau.CursorState` (`Session.cursor(c)`) · new

A frozen snapshot of one cursor, all read under one lock: `at`, `auto`,
`busy`, `command` (the running step is a command's, D16 §2; false at rest;
`Machine::in_command`), `next`, `items`, `labels`, `reference` (D39; `None` until one is set),
`moves`, `moves_since_step`. Later changes
do not reach it, so `busy` and `at` cannot disagree. It replaces the separate
per-cursor reads (`at`, `auto`, `busy`, `next`, `items`, `labels_of`,
`moves_of`, `moves_since_step`). The lists are Python objects only when read.
A snapshot copies the cursor's items and labels, not its moves: `moves` and
`moves_since_step` are read from the session when asked (a move list is
append-only, so the snapshot keeps where it ended), which raises `Closed` once
the session is closed, and a move made after the snapshot is not in them.
Its `repr` shows the cursor, `at`, `auto`, `busy`, `next`, the item and
label counts and the reference, never the session behind it. Not the hook's `Cursor` handle,
which acts; this only reads.

### close, Closed (the session's)
`Session.close`, `tau.Closed` · new

(Closing a *cursor* is **close (a cursor)**.)

Drops the store and releases the lease without writing what is not yet
synced, as a crash would. Every later call, a second `close` included,
raises `Closed`. A failed save leaves the session in the same state: the
store is gone with its lease, and reopening from disk is the recovery.

### Poisoned
`tau.Poisoned` · new

A call panicked inside the session's lock; the session raises it from then on.
Not core's: a binding-level guard so a core bug (a panic) is not followed by
more calls on possibly torn state. The call that panicked raises
`PanicException` (pyo3's, a `BaseException`); every call after it raises
`Poisoned`. Load the session again.

### close (a cursor), closed cursor, Close
*spike* `Session::close`, `Machine::close`, `Session::closed`, `Record::Close { cursor }`,
`Error::Closed` · D17 · new

Closing a cursor appends a **`Close { cursor }` record** to the log (a tombstone, with no `by` or
`time`) and takes the cursor out of play. A **closed cursor** keeps its id (ids stay dense:
`open` takes `at.len()`), its last node (still in `at`), its labels, and its moves. It leaves
`cursors()` and the clients' views, is not woken on load, and has no auto-step. Its pending items
are removed in the same sync, so none sits in the scratchpad addressed to a cursor that can
never take it. `Machine::close` is refused with `Busy` unless the cursor is at rest, and aborts
nothing: the driver aborts and waits first (**close_cursor**). `Session::closed()` lists
`(cursor, last node)` for each closed cursor, in id order. Every other call on a closed cursor
fails early with `Error::Closed(cursor)` ("cursor 3 is closed"), checked once in `Session::at`
(`input`, `send`, `add_item`, `step`, `set_auto`, `go_to`, `abort`, the hook calls, `next_job`,
`answer`, `cursor(c)`, `watch`, `rest`, a second `close`, and `set_label` onto it); allowed are
`label(l)` for a label on it, moving that label off, and `remove_label`. Replay applies the same
rule: a record after the `Close` that names the cursor, a second `Close`, or a `Close` of a
cursor never opened is `BadRecord`. `reconcile` drops items addressed to a closed cursor, which
covers a crash between the log's sync and the scratchpad's rewrite. The file `VERSION` is
unchanged: `Close` is an additive record. Closing the last open cursor is allowed.

### CursorClosed
`tau.CursorClosed(NoSuchCursor)` · D17 · new

The Python form of `Error::Closed`. A subclass of `NoSuchCursor`, so code that catches that
still works; the name and message ("cursor 3 is closed") say the id is real and its last node is
in `closed()`. Not `Closed`, which is the session's.

### close_cursor
`Client.close_cursor(cursor)`, `TreeHandle.close_cursor(cursor)` (async), `Session.close_cursor`
(the core call) · D17 · new

Abort the cursor's step as `abort` does (cancel the effect, stop its command, decline open
questions), wait for it to rest, then `Session.close_cursor`. If the cursor woke in between
(a sync tool on a worker thread added an item), core's `Busy` sends the driver round again; each
round aborts what woke it and waits for a rest, so it never spins. Anyone waiting on the cursor
sees the abort: a `rest` already waiting returns `Aborted`. A tree handle refuses its own
cursor (`ValueError`), as `rest` and `abort` do: closing it would wait on itself. Driver memory
for the cursor is dropped when the close lands (its view, last ending and hook error, and the
question decline mark). The name is not `close` because `Client.close()` and `Session.close()`
mean something else.

### reopen
`Client.reopen(cursor)`, `TreeHandle.reopen(cursor)` -> the new cursor id · D17 · new

`open(at=` the closed cursor's last node `)` plus moving each of its labels onto the new cursor, and
giving it the closed cursor's reference, if it had one (D39, proposed).
Composed in the driver, not core. `ValueError` ("cursor 3 is open") if the cursor is open, `NoSuchCursor` if it was never
opened. The new cursor is opened by the client, or by the handle's extension.

### CursorGone
`tau.CursorGone(cursor, at)` (`_events.py`) · D17 · new

The state event for a closed cursor: the client drops its `CursorView`, and `at` is the last node,
for restarting. A cursor has one state event at a time: its `CursorView` while open, its
`CursorGone` after. In a **Feed** buffer it replaces that cursor's `CursorView`. The connect
snapshot sends one per closed cursor, before `Labels`, so a label never names a cursor the
client has not been sent. There is no `Closed` or `Removed` delta on `CursorView`.

### busy, at rest
*spike* `Machine::busy`, `Step::resting` · new

A cursor is busy while a `Step` exists for it that is not `resting()`, or
while a go-to waits for its aborted step to rest (the go-to applies in the
next `next_job`). So a busy cursor always needs `next_job`, and a driver needs
no separate poll. Never stored; every cursor loads at rest.

## The step

### step
*spike* `Step` · retires turn (four senses), loop turn, agent run,
submission, cycle

One pass of the phase loop for one cursor, `pre_step` to `post_step`.
`Step::wake(session, cursor, asked)` starts one; `next_job` and `answer`
drive it; `abort` and `resting` are its other calls. Private state:
`cursor`, `pos`, `asked`, `seen`, `first_move`, `out` (a job is
handed out and not yet answered; which kind is `pos`'s), `draft`, `error`,
`ending` (no longer `Done` once aborted, so no later phase applies), `batch`.

### asked
*spike* `Step::asked` · new

The step was a frontend's `Session.step`: its phases run whether or not auto-step is on (auto-step is left as it was).

### phase
*spike* (positions of `Pos`) · new

Input, sample, or tools. Each: pre hook on the effect, effect, pre hook on
the draft, commit, post hook. Applies only if not aborted, auto-step is on
or the step was asked, and its condition holds at its start.

### Pos
*spike* `step::Pos` (private) · new

Where a step is: `PreStep`, `Input`, `PreSample`, `Sample`, `PreReply`,
`PostReply`, `Tools`, `Calls`, `PostResult`, `PostStep`, `Rest`.

### transition log
*spike* `tau_core::transitions`, cargo feature `transitions` · new

Off by default and absent from every wheel. With it on, each position change
of a step (`Pos` to `Pos`, the job handed out or the answer that caused it) is
written once per scenario to stderr as a `TAU-TRANSITION` line. It exists so
`scripts/diagrams.sh` can draw the step's position graph from what the tests
actually did (`docs/as-built/diagrams/`). It changes no behavior.

### next
*spike* `tree::next`, `Session::next`, `Next` · retires `LoopPosition`

What a walk needs: `Sample` (last message-bearing node is `User` or
`Results`), `RunTools` (a batch), or `Wait`. Never looks below `at`.
`Session::deciding` returns it with the node that decided it (the last node
that is not `Config` or `Custom`); a batch is read from that node, not from
`at`, which may be a `Custom` node written after the reply.

### job
*spike* `Job` · new

What the step asks the driver to do: `Hooks { point, draft, node, ending }` (the
subject is whichever of the three the point is about),
`Sample`, `RunCalls { node, calls }` (`node`: the `Assistant` node holding the
batch; the driver refuses an empty one), `Pending` (calls outstanding),
`Rest`. Only waits are jobs; writes never are. `Job`, `Answer`, `SampleEnd`,
`RunCall`, and `Hook` are exported from `tau`: `Session.next_job` and
`answer` are the job loop a driver runs, and a frontend of another kind can
run it too.

### retired handle
Python `TreeHandle.retire` · new

Python retires a handle when its hook coroutine returns, before the job is
answered; a **lifecycle handle** (the tree handle an extension's `start` is given, D32 §4) when
the extension's `stop` returns, or when it is stopped without one (`NotInHook`: "extension X is
stopped"). A retired handle can still read (`walk`, `items`, `children`, ...); it
cannot write at all: every write, `ask`, and own-cursor call raises
`NotInHook`. A node handle is retired when its tool hook returns. A handle
from an earlier job, step, or cursor is retired by then. This is the only
check of handle identity: core knows only whether a cursor hook job is out
for a cursor (`in_hook`).

### Answer
*spike* `Answer` · new

What the driver answers with: `Hooks { stop, draft }`, `HookFailed(error)`,
`Sampled { parts, end }`, `CallDone { call, outcome }`. Each is accepted only while the job it answers is out; any other answer is `WrongAnswer`.

### SampleEnd
*spike* `SampleEnd` · new

How a sample ended, as the driver saw it: `Finished { stop, reason, meta }`
(the provider's finish), `Failed { error, meta }`, or `Cancelled` (the cursor
was aborted). Answered with the parts streamed so far in `Answer::Sampled`.
The driver reports what happened; core decides what the tree records: a
finish is the reply, a cancel with parts an `Interrupted` reply, a failure
with parts an `Error` reply (and the step fails), and a cancel or failure
with no parts writes no reply (a failure leaves a `sample_error` side node).
With parts, the driver puts the failure into the `Failed` `meta` as
`{"error": {"message", "status"?, "retry_after"?}}` (over any `error` the
response `meta` had), so the `Error` reply says why. Core still treats `meta`
as opaque.

### RunCall
*spike* `RunCall` · new

One call handed out in `Job::RunCalls`: `{id, tool, args_raw}`.

### draft
*spike* `Draft` · retires the plan's draft under `target`

What the current phase will commit: `{body, delivers, by}` (the constructor
takes them in that order). Carried in a
`Hooks` job; the edited one comes back in `Answer::Hooks`, and a hook that leaves
none (`None`) means commit nothing. A halt discards it; an abort commits it. Python subjects: input draft, sample draft, reply
draft, call draft (Phase 4).

### answer
A pre hook supplying the effect's result so it does not run: a reply from
`pre_sample`, an outcome from `pre_tool`. The same relation as `Answer` to a
job, one step earlier: the result stands in for the effect. (A question's reply
is a *response*.)

### effect
The outside work of a phase: the sample, or running the calls. Abort
cancels only effects.

### join
*spike* (`Step::join`, private) · new

When every call of the batch has an outcome: core writes the `Results` node
in call order and moves onto it.

### ending
*spike* `Ending` · new

How a step ended, the subject of `post_step`: `Done`, `Halted(reason)`,
`Failed(error)`, `Aborted`.

### halt
A cursor hook returning a string: later hooks at that point skip, the draft
is discarded, auto-step goes off, `post_step` gets `Halted`. In `pre_input`
the item is removed and its client gets a notice.

### rest rule
*spike* `Step::after` (private) · new

After `post_step` with a `Done` ending and work left (auto-step on and
`next != Wait`, or input pending): the next step starts at once if the cursor
moved since the step woke (`cursor.moves(since_step=True)`), else auto-step
goes off and the cursor rests. A cursor never tries the same thing twice
(model.md §6, with John's ruling). An item added since the step woke starts a
step regardless; that step answers to the same rule.

### wake
*spike* `Step::wake` · new

Start a step on a cursor at rest: an item added, opening, load, a go-to,
`Session.step`, auto-step turned on. Load: `Machine::loaded` wakes every
cursor of the loaded session (auto-step is off, so `pre_step` and `post_step`
only); `Session.create` does not wake its first cursor.

### auto-step
*spike* `Session::auto` · retires step mode, suspension, `api.suspend`,
responder

A cursor's only flag. On: phases run and steps follow one another while
there is work. Off: a woken cursor runs only `pre_step` and `post_step`. Goes
off on abort, halt, failure, go-to, `StepLimit`, a step that did not move the
cursor (the **rest rule**), and load. Any reader sees the change the same way:
`Session.auto(cursor)`, `cursor.auto` in a hook.

### StepLimit
`tau.StepLimit` (`_step_limit.py`) · extension, retires `Config::max_steps`
and `Session::taken`

`StepLimit()`: an extension that guards loops where the cursor does move
each step (D1). Its `limit` is its option (`step_limit.Options`, `limit` default 50, at least 1;
D16 §6): `extensions.step_limit.limit` in the config files, or `/config step_limit` for a
branch; a bad one fails the step at `pre_step`. It keeps its own count per cursor (core keeps none), read
and changed at three hook points with `cursor.auto`: `pre_input` sets it to 1
(the step that takes an input is the first; there is no `post_input`),
`pre_step` adds one while auto-step is on (a command's step, `CursorState.command`, is attended:
it is not counted, and the count starts over, so the steps after a command that turned auto-step
on get the whole `limit`), and `post_step` turns auto-step off
once the count reaches `limit`, then starts the count over, as it also does on
seeing auto-step off. Whoever resumes the cursor gets another `limit`.

### partial_calls
not yet spiked · `Config` field

`text` (default) or `omit`: how a never-run call is rendered on resend (Q27).
The `text` markup is `[tool call <id>: <tool> <args_raw>]` (see `OpenAIProvider`).

### abort
*spike* `Step::abort` · retires `AbortSignal`, abort-tree, `rollback`

Esc. Auto-step off, no later phase; returns whether the driver must cancel
the effect in flight. Never cancels a hook.


### in_hook
*spike* `Step::in_hook` · new

True while a cursor hook job is out and not yet answered. A hook's own-cursor
calls (`Machine::hook_*`) are allowed only then, and a call made with
`hook: Some(cursor)` skips its sync only then; a frontend's or the driver's
call always syncs. A go-to or abort during a hook, cursor or tool, aborts
the step and the hook finishes (Q34).
### crash mid-batch
What a crash mid-batch leaves: the cursor at rest at the unanswered batch,
every outcome lost (D4). Input goes under it; a step re-runs it.

### reconcile
*spike* `Session::reconcile` · new

What load does after replay: every open cursor's auto-step off, and every
delivered item dropped, and every item addressed to a closed cursor (I7).

### load
*spike* `tree::load(records, scratchpad)` · new

Reload (I7): replay the log's records in order, take the scratchpad file,
`reconcile`. Pure; the store reads the files. A record that cannot apply (a
node id or cursor out of sequence, a move from a node its cursor is not at)
is `Error::BadRecord(position)`; so is a logged root that is not a `Config`.

### sample, context, message
retires completion, model call, `ExtensionContext`/`ctx`, the `context`
hook, message entry, `AgentMessage`

A **sample** is one provider request over the **context**, `walk(at)`, with
`config_at(at)` (I1). A **message** is the provider's wire unit, never stored.

### config
*spike* `tree::Config`, `Body::Config`, `Tree::config_at` · retires config
entry, `CONFIG_KEYS`, `Settings`, model entry

How a step runs. Its data is a JSON object with at most two keys: `"model"`, a qualified
name, and `"extensions"`, `{"<extension>": {"<option>": value}}` (D16 §4). It names a model
and holds nothing resolved from the config files (no URL, no key variable, no settings;
D13). A node holds just what it changes: `Cursor.set_model(model)` and `Cursor.set_options(**changes)`
write it as a value (see *value node*: nothing where the settings in force say it already, an
equal `Config` child stood on, else a new one in canonical text), and
`model_config(model=None, extensions=None)` (`tau._config`) builds it with the default separators, and `config_fields(config)` reads it back, raising `ConfigError` for any other shape (a
key other than those two, a `model` that is neither `null` nor a non-empty string, `extensions`
that are not an object of objects). **`"model": null` clears the model** (`ConfigFields.clears_model`;
D39 §3, proposed): from that node down no model is named until a later node names one, and the
options are as they were; a sample there fails with `Unconfigured(node, cleared=True)`. `config_at(n)` is the nearest `Config` on `walk(n)` (D5), recorded per
node when it is added (`Session::configs`), so it costs the same at any depth; core reads
nothing in it. The driver therefore **folds the walk** itself: the model is the last one
named on it (`ExtensionOptions.model(node)`; `ConfigError`, so a failed sample, if none names one), and
an option is the last one set on it (`ExtensionOptions`), each node adding to those before
it. The model resolves in the `ModelCatalog` at each sample. An **unset** `Config` (below)
starts the fold again.

### unset (a config), Unconfigured, configured
core `Config { data: None }`, `Config::unset`, `Config::is_unset`; Python `Config(None)`,
`Config.data` `None`; `tau.Unconfigured` (module `tau._config`), `configured` (`tau._config`,
private) · D39 §2 · new · proposed, pending John

A `Config` node that holds no config: still a `Config` (the search for the nearest `Config` is
unchanged), and its `data` is `None` (`null` in a record and on the wire). On the walk of a
cursor's `at` it means nothing is configured from there down: the fold of the walk (the model, each extension's
options from the branch) starts again at the nearest unset `Config`, and the config files' layers
still apply. A new session's root is one (see *root*). A log that holds an unset `Config` is
store version 5 (`VERSION`; a `Reference` alone is `REFERENCE`, 4), written only once a log holds
one, so a session from before keeps its version. `config_fields` refuses an unset config
(`ConfigError`: it sets nothing); a fold checks for it first. **`Unconfigured(node)`** (a
`ConfigError`, so a `ValueError`) is what `ExtensionOptions.model` and so `handle.model()` raise
where no `Config` below the nearest unset one names a model; `node` is that unset node. A sample
there fails as any sample that cannot be made does: core writes a `sample_error`, the step ends
`Failed`, auto-step goes off, and the error says `/model sets one` (the driver adds that; core
has no commands). A walk with no unset `Config` and no model (a session from before D13) is a
plain `ConfigError`, as before. **`configured(read)`** calls a model reader (`cursor.model`) and
gives `None` for `Unconfigured`: for a reader with something to do where none is configured (the
budget, the router, an agent's prefix, compaction's and `token_calls`' `pre_sample`, which then
do nothing, so the sample's own failure is what the client sees). `CursorView.model` is `None`
there; clients show it, and an unset node, as `unset`.

### ModelConfig, ConfigError
`tau.ModelConfig`, `tau.ConfigError` (module `tau._config`) · new

The **resolved model**, built by the driver at each sample from the
`ModelCatalog` and the name in `config_at(at)`; no node holds it. Fields:
`model` (the name as its API spells it), `base_url` (optional; an http or https
URL; a provider that needs one says so in its `check`), optional `api_key_env`,
the *name* of the environment variable holding the API
key, `provider` (default `"openai"`; a name in the driver's provider map), for a
literal `api_key` in a file `literal_api_key` (hidden from `repr`), `max_tokens`
(optional positive integer), `context_window` (see *context_window*), `images` (D30: whether the
model takes images; the model key `images`, a boolean, default `false`), `image_tokens` (optional
positive integer: the most one image costs on the model, as its server caps it; see *ImageRule*),
`sections` (see *model
section*) and `options` (see *options*; stored as a deep read-only copy: objects become read-only mappings, lists
tuples). Invalid values raise
`ConfigError` (a `ValueError`), which also reports a `Config` that is not a
model name and a name the catalog lacks (`model 'x' is not in your config`);
the driver turns those into a failed sample. `api_key(environ)` reads the key
at sample time (the provider's environ); it is never a field, so it reaches no
node and no log (tested). Groups, merging, and files are `read_models`.

### context_window, Price
`ModelConfig.context_window`, the model key `context_window`; `Price` (`tau._usage`, private since D28), usage's section key `price` · D24 M2, M3 · new (8E-2); price moved by D28 section 7

**`context_window`** is the model's context size in tokens: an optional positive integer, read from
the config only (D24 ruling 9). No provider reads it; `usage` shows `ctx` from it and compaction
triggers on it. It stays a core model key because two built-ins read it (D28 section 7).
**`price`** (`models.X.usage.price`, usage's model section; `models.X.price` is a `ConfigError`
naming the new place) is a model's cost in USD per million tokens, a `Price` of four
`Decimal`s: `input` (prompt tokens neither read from nor written to the cache), `output`,
`cache_read` and `cache_write`. All four are required: a model that charges nothing for writing
the cache repeats its `input` price (D24 ruling 6), and a `price` with a field missing, below 0 or
not a number is a `ConfigError`. A fifth, **`cache_write_1h`**, is optional (D26 section 2): the
price of a cache write kept for an hour (a reply's `written_1h`), which is `cache_write` when it
is not given. Money is `Decimal`, built from the text of a JSON number, so
`0.15` is 0.15 and a sum of thousands of replies does not drift. Both layer like the others
(a section merges by key across layers and down through groups) and show in `tau config
show`.

### model section, model_options
`ModelConfig.sections`, an extension's `model_options` attribute, `TreeHandle.model_options(name=None)` (module `tau._model_sections`) · D28 section 7 · new

A **model section** is `models.X.NAME`: a JSON object in a model's (or group's) config that belongs
to the extension named `NAME` (any key of a model that is not a model key and holds an object).
Core carries it unread as `ModelConfig.sections[NAME]`, a deep read-only copy; it layers and
inherits like `options`. The extension declares **`model_options`**, a frozen dataclass whose
fields are the section's keys (its `__post_init__` checks and converts), and reads its section of a
model with a handle's **`model_options(name=None)`** (an absent section: the type built with no
arguments). A section the type refuses is an error at `tau config check` and at the start; one
naming no loaded extension, or one that declares no `model_options`, is a warning and ignored. An
extension named like a model key cannot declare one. usage's is `ModelOptions(price)`.

### leaf built-in
checked by `scripts/check_rules.py` (`LEAVES`) · D28 section 6 · new

A built-in nothing in `python/tau` imports but the table of built-ins (`_builtins.py`'s
`BUILTINS`), so deleting its module and that one row leaves a working τ. `usage` is one; what it
shares with the core (the counting rules) is public in `tau._counts`.

### resolved_model, model(at=)
`TreeHandle.resolved_model(name=None)`, `TreeHandle.model(at=None)` · D24 M4, M5 · new (8E-2)

On every handle (a cursor, a batch's node, a tree handle). **`model(at=node)`** is the qualified
name of the model the branch at `node` is on (the fold of its `Config` nodes the driver samples
with), so a reply is read with the model it was sampled with; `at` defaults to the cursor's node
or the batch's, and a tree handle must give it. **`resolved_model(name=None)`** is the
`ModelConfig` the catalog resolves for that qualified name now, with its `context_window` and
`sections` (`name` defaults to `model()`); `ConfigError` if the catalog has none. `handle.model_config`
was never built; `tau.model_config` is the `Config` node builder.

### Usage (extension), cache notice, budget
built-in `usage` (`_usage.py`; not exported: reached through `load_extensions` only, D28 section 6), options `cache_notice` and `max_usd`, command `/usage` · D24 section 3 · new (8E-2)

The built-in extension that shows what the session used and spent. At `post_reply` it shows, on
the cursor, one line: `12.3k in · 96% cached · 812 out · $0.017 · ctx 7% · $0.017 session`
(`cached` only when the server reported it; the dollar figures only for a model with a price,
`models.X.usage.price`, read through `model_options`;
`ctx` only for one with a `context_window`; a session total that left out replies of an unpriced
model ends in `+`). `/usage` prints a row per model (samples, input, cached share, cache
writes, output, cost) and a total; `/usage json` (the command's `format`) answers the same rows as JSON (see *usage contract*). Cost is computed when shown from the price in the config
now, never stored, and a reply is priced by `model(at=its node)`. Every reply in the tree counts
(summaries and sub-agents too), except a copy, a reply rewritten from another, or a reply that was
not sampled by a provider (an extension's answer to a sample is not billed): `counted` is the
one rule (`copied_from` and `derived_from` both unset, `by` is `Provider`). The **budget** is the
option `max_usd` (dollars; unset: none; read at the cursor's position like any option, so `save`
or the user config covers every branch): once the session's whole-tree spend, the same total as
above, reaches it, `pre_input` refuses new input and `pre_sample` halts a tool loop before its
next sample, both with `budget: $X of $Y`. A reply that reported no usage (finished, or cut by an abort) is **estimated**, never free: its
input is `count` of the walk to its parent and its output `count` of its own node, both `upper` (the
counter's count, else the byte ceiling), priced at its model. A later reply that reports usage
corrects it: the input it holds beyond the nearest earlier reporting reply's input and output is the
cost of the nodes between them, split in proportion to their estimates, and each silent reply's
estimate becomes its share (nothing is written; it is worked out when read; with no reporting reply
before, nothing is corrected). `/usage` shows the estimate as `~$X` on its own line, outside its
totals. A model with no price cannot be estimated: both hooks refuse with `budget: no price for
model NAMES, set its price or unset usage.max_usd`. The **cache notice** is a `tell` to every client, once per
model, after a reply with `cached` reported as 0 and at least 4,096 input tokens that follows a
reply of the same model by under 300 seconds. `/usage` ends with one line on how counts are made before
a request is sent (D26): `counts: reported only, with byte ceilings for what is not sent yet`, or
`counts: reported, and by the NAME extension for what is not sent yet` when a counter is loaded.
Before that line comes the **window note**, one line for each model whose server reported a
window (`meta.server.n_ctx`, llama.cpp) other than the config's `context_window`: `local:qwen:
the server reports a window of 32768 tokens; the config says 40960 (context_window)`. The config's
is the one τ uses (D24 ruling 9); the difference is said, never applied.

### Reading, reading, counted
`tau.Reading`, `tau.reading(node)`, `tau.counted(node)` (module `tau._counts`) · D24 section 3 · new (8E-2); public (D28 section 6)

The **counting rules**, public so that a replacement for `usage` (or any extension that reads
bills) need not copy them. **`Reading`** is one reply's normalized `meta.usage`: `input`,
`output`, and `cached`, `written`, `reasoning`, `tool_prompt` and `written_1h` (D26 section 2, see
*usage facts*), each `None` when the server did not report it. **`reading(node)`** is a reply's
`Reading`, or `None` when its provider reported none; `ValueError` for a reply whose usage cannot
be read (not the normalized shape, more `cached` plus `written` than `input`, more `written_1h`
than `written`, or a `usage_raw` the provider could not normalize), which `/usage` lists as
reporting no usage, with the reason. **`counted(node)`** is the one rule for "this reply counts":
a reply sampled by a provider (`by` is `Provider`) that is neither a copy nor derived
(`copied_from` and `derived_from` unset). The meter (D26), compaction, prune and the TUI use them
from `tau._counts`; nothing but the table of built-ins imports `tau._usage` (D28 section 6). **`said`** is what the reply's
words cost without its thinking: `output` less `reasoning`, a `reported` count whose bound is 8
(`REASONING_BOUND`) where thinking was taken out. A summary's count is its reply's `said`.

### options
`ModelConfig.options`, the model key `options` · D15 · new

A JSON object only the named provider reads (a thinking budget, `delay_ms` for the
mock). Layers merge it like any object, and a group's passes down to its models
and merges with theirs; a `null` inside drops that key. The loader checks only that
it is an object; the provider's `check` checks what is inside, so a misspelt option
fails `tau config check`. The driver also calls `check` before every sample and fails the
sample with the problems listed, so a bad option never reaches `sample`. An `options` that
is not an object is a problem at its key, whatever the group above it holds.

### api_key_env
`ModelConfig.api_key_env` · a model's key in the config files

The name of the environment variable that holds the API key. Unset or empty
when named is a `ConfigError`, which the provider reports as a failed sample.
No variable named: no `Authorization` header.

### user config, project config, TAU_HOME
D13 · retires 0.15's `~/.tau/config.json` reader

The **user config** is `$TAU_HOME/config.json` (`TAU_HOME` defaults to
`~/.tau`); tau owns it and may rewrite it. A **project config** is
`.tau/config.json` in a trusted directory. Layers, nearest wins: user,
project, session settings.

### session settings, TAU_SETTINGS
module `tau._session_settings` (`SessionSettings`, `ENVIRONMENT`, `merged`) · D13 (8E-6) · new

The layer nearest a run (the "CLI layer" of D13 before 8E-6, still `cli=` in the
`read_models` family; a problem or value from it has the source `session`). It has the shape of a config file's
`extensions` and `load` keys, merges with the files by the same JSON rules, applies to one
start of any program (`tau`, `-p`, `serve`) and is never written. Two inputs, `--set` over
the **`TAU_SETTINGS`** environment variable (a JSON object): `--set load.KEY=true|false`
switches an extension source, `--set EXTENSION.FIELD=VALUE` sets an option. Nothing else is a
session setting. `SessionSettings.of` reads both; `refuse_missing` fails a `--set load.KEY`
that no source has (a typed flag is a typo; a file or the variable only warns).

### start warnings, Started.warnings, missing_tools
modules `tau._session_start` (`start_warnings`, `Started.warnings`, `Opened.warnings`),
`tau._extensions` (`load_key_warnings`) · D13 (8E-6) · new

Configuration that names something a start does not have is a warning, never an error, and is
ignored: a `load` key no source has, `extensions.NAME` of an extension not loaded or without
options, a tool name nothing provides, an option field the extension does not have. `option_problems` makes them (severity `warning`; a value
an option type refuses stays an `error`); a start collects them in `Started.warnings`, one line
each, and `tau`, `tau -p` and `tau serve` print them on stderr as `tau: config: warning: ...`.
An options type may define **`missing_tools(tools)`**, the fields that name a missing tool with
those entries (`tool_problems` is the same as sentences). What τ itself writes (`/config`, `tau
config set`) is refused instead (`save_options(tools=)`).

### config clean: `--clean`, `--purge`, `--layer`
module `tau._config_clean` (`Cleaning`, `Against`, `clean_layer`, `clean_files`) · D13 (8E-6) · new

`tau config check --clean` removes from a layer file what the warnings are about and any option
field its type refuses; `--purge EXTENSION` turns an extension off and removes all its options.
`--layer user|project` (default `user`) names the file; a changed project file is untrusted until
`tau trust` approves it again. `Cleaning` is what was asked, `Against` what the start has.

### group, qualified name
D13 · new

A **group** is a config object with a `models` object; its other keys apply to
every model inside, and groups nest. A model's **qualified name** is the path
of group names and its own name joined by `:` (`free_tokens:gpt-6-sol`).
Names may not contain `:`. A `Config` node stores a qualified name; a bare
name is only a search term.

### read_models, check_config, ModelCatalog, ResolvedModel, Origin, Layer, Severity, ConfigProblem
module `tau._config_layers`; all exported · D13 · new

`read_models` is the catalog without files or trust: how a program that embeds
the driver builds a `ModelCatalog` from a mapping (`read_models(cli=...)`). A
frontend that reads files calls `load_config`. `Origin` is the item type of `explain`, read
by attribute (`key`, `source`, `group`). A **`Layer`** is a `Path` or a `LayerText`; a
**`Severity`** is `"error"` or `"warning"`.

`read_models(user, project, cli)` reads the layers (each may be absent; `cli`
is a mapping in the file's JSON shape), merges their raw trees (objects by
key; lists and scalars replace; `null` drops, including a key a group passes
down), then resolves every model. It raises `ConfigError` listing every
error; it finds and trusts no file. It returns a **`ModelCatalog`**: `models`
(qualified name to **`ResolvedModel`**: the `ModelConfig` and one **`Origin`**
per key, the layer, file path or `"cli"`, and the group that set it, `None`
for the model itself), `default_model`, `warnings`, and `extensions` (the merged `extensions.<name>` objects of the
layers, per option; checked by `check_config`'s `extensions`, not by the loader: it does not know the
extensions), `load` (the merged top-level `load`: source key to `true` or `false`, a `null` dropping an
inherited key), `load_sources` (the layer, file path, that set each `load` key; see *load*),
`system_prompt` (the merged top-level string, `None`: no layer sets one) and `system_prompt_source`
(the layer that set it; see *system prompt*).
`find(name)` returns the
qualified names matching a qualified or bare name (0, 1, or many: the caller
decides), `resolve(qualified)` the `ModelConfig`, `explain(qualified)` the
origins. `check_config(user, project, cli, environ, *, providers, extensions=())` (`providers`: the
driver's map of name to provider, required) accepts exactly those provider names and
adds each provider's `check(model)` problems for every model naming it (at the
model's path, as `model 'x' (mock): ...`). It returns every
**`ConfigProblem`** (severity `error` or `warning`; file, dotted path, and
for JSON syntax errors line and column) instead of raising: syntax errors,
duplicate keys, unknown keys with a suggestion, `:` in a name, a missing
`model`, wrong types, an unknown `provider`, a bad `max_tokens` or `options`, a `default_model`
not in the config, 0.15's `backend` key, and as warnings a literal `api_key`
and (given `environ`) an unset `api_key_env` variable. A literal `api_key`
is held only in `ModelConfig.literal_api_key` (hidden from `repr`) and never
in a problem, origin, or catalog text. `api_key` and `api_key_env` are one
setting: the nearer one wins and drops the other. The first layer to define a name sets whether it is a model or a group; a later layer
giving `models` to a model is an error, and otherwise only tunes it. a `base_url` that is not an http(s) URL with a host (including one `urlparse` rejects) is an error at that key. `provider` unset shows in `explain`
with source `"default"`. The top level takes `models`, `default_model`, `extensions`, `load` and `system_prompt`;
frontend settings will widen it in a later part.

### trusted directory, trusted.json
D13 · new

A project directory whose `.tau/` the user approved, listed in
`$TAU_HOME/trusted.json` with a hash of its `.tau/config.json`, of its `.env`, of every file under
`.tau/extensions/` (`extensions_sha256`) and of `.tau/SYSTEM.md` (`system_sha256`) (D19 §4);
a changed hash is untrusted again, and so is adding the first extension file or a `SYSTEM.md`. The
project is the nearest `.tau/` upward from the
working directory, stopping at `$HOME`. Only a trusted directory's project config, `.env`,
extension code and `SYSTEM.md` are used, and what is used is the bytes that were approved. Approval also makes `.tau/` the user's, mode `700`, with a
`.gitignore` of `*`.

### safe_block, safe_text, user_config_path
module `tau._trust`; only `safe_block` is exported · D13 · new

`safe_block` is exported for a frontend that prints an exception from config
loading (the examples do): the exceptions carry file text unescaped. `safe_text(text)` (internal) writes every control, format (such as U+202E), line/paragraph separator and surrogate character as an escape (`\x1b`, `\u202e`; a byte that was not UTF-8 in a name as `\xff`), so output always encodes; `safe_block(text)` does it line by line, splitting only on `\n`; everything printed from config
data goes through it (the trust report, `tau config check`, `--show`, suggestions, the pick menu). Model
and group names may not contain control characters (the checker errors at that path). `user_config_path(home)` is
`<home>/config.json` or `None`.

### tau_home, find_project, ProjectSearch, refuse_special, create_project, project_config_path, ensure_trusted, Trusted, UntrustedProject, TrustError, is_interactive, terminal_ask, project_environment, LayerText
module `tau._trust` (`LayerText`: `tau._config_layers`); only `Trusted`, `UntrustedProject`, `TrustError` and `LayerText` are exported · D13 · new

Everything here but those four names is internal: the outside reaches it
through `load_config` (finding, trusting, `.env`), `tau trust` (approval and the
report), and `tau config check`. Tests do the same.

- `tau_home(environ)`: `$TAU_HOME` or `~/.tau` (`~` from `environ["HOME"]`).
- `find_project(start, environ)` returns a **`ProjectSearch`** (`root`, `skipped`): the
  nearest directory upward whose `.tau/` is a real directory owned by you, or `root` of
  `None` and in `skipped` why the nearest `.tau` the one walk passed over is not a
  project (a symlink, or not owned by you); `tau trust` says that instead of making a
  project when the `.tau` is `DIR/.tau` itself, and makes it as usual when it is further
  up (and removes the `.tau/` it made if approval fails). A symlinked or foreign `.tau` is skipped and the search goes on.
  `$HOME` itself and the directory whose `.tau` is `TAU_HOME` are never a project; the
  search stops at `$HOME` (outside it, runs to `/`). `refuse_special(path, environ)` is
  `TrustError` for `$HOME`, `TAU_HOME`, anything inside it, and the parent of a `TAU_HOME`
  named `.tau`. `create_project(root)` makes `<root>/.tau/` (mode `700`).
  `project_config_path(root)` is `<root>/.tau/config.json`.
- `trusted.json` (in `TAU_HOME`, written atomically) holds per project the sha256 of the
  approved config bytes and of the approved `.env` bytes (each behind a marker byte, so an
  absent file differs from an empty one), which decide, and a redacted copy of the config
  (every `api_key` value replaced by `(secret)`, canonical JSON) for diffs. D19 §4 adds
  `extensions_sha256` (the digest of the (path, sha256) list of every regular file under
  `.tau/extensions/` except `__pycache__/` and names starting with `.`, with the marker for a missing directory), `extensions`
  (the per-file map, for diffs) and `system_sha256` (`.tau/SYSTEM.md`, with the marker).
  D24 section 12 adds `mcp_sha256` and `mcp` (the project's `.mcp.json` and `.tau/mcp.json`, as
  `prompts_sha256` and `prompts` hold the prompt files; a record without them approved a project
  with neither). The record's reading and writing is `tau._trust_record` (`Approval`, `approved`,
  `record`, `redacted`, `write_atomically`), moved out of `_trust.py`.
- `ensure_trusted(root, home, *, ask)` returns a frozen **`Trusted`** (`root`,
  `config_text`, `env_text`, `extension_files` (the approved files under `.tau/extensions/`,
  relative path to bytes; `None`: no such directory), `system_md` (the approved bytes of
  `.tau/SYSTEM.md`, `None`: none; what D20's assembly reads, never the file), `layer()` as a `LayerText`, and `read_models(user=, cli=)`
  returning the catalog from the approved text; callers use these, never
  `project_config_path`, which is for display) if both hashes match. Otherwise it builds
  the report, the text a user reads before agreeing: the project config itself with
  `api_key` values blanked, the variable names (never values) its `.env` sets, the `.tau/`
  checks (mode, `.gitignore`), the files under `.tau/extensions/` with their sizes and the size of
  `SYSTEM.md` (never any code), and for a changed project a unified diff of the redacted
  configs ("a secret value changed" when only a secret did), ".env changed since you
  approved it", and which extension files were added, removed or changed and whether `SYSTEM.md`
  changed. With no `ask` (no live terminal), or on a no, it raises
  **`UntrustedProject`** (message: the report and `tau trust <root>`, the path
  shell-quoted, the command left out when the config or `.env` has errors to fix first;
  `layer`: the config it holds, to show its problems). On a yes it sets
  `.tau/` to `700`, writes `.tau/.gitignore` (`*`, mode `644`) if missing, and records the
  hashes. With an `ask`, a config or `.env` with errors cannot be approved: **`TrustError`**
  (a `PermissionError`, with `where`: the path it is about, if any) is every other refusal.
  `terminal_ask(stdin, stdout)` and `is_interactive(stdin, stdout)` are the terminal side.
  `project_environment(trusted, environ)` overlays `environ` on the approved `.env` of a
  `Trusted` project (`None`: just `environ`). A **`LayerText`** is a config layer already
  read (source and text), accepted where a layer takes a `Path` (`read_models`, `check_config`); it is exported because `UserConfig.project` and `Trusted.layer()` are one.

Rules. (A) The config and `.env` are read once per `ensure_trusted`; report, question, and
approval use those bytes, and approval refuses ("changed while you were
reading; run again") if either differs. (B) Everything read inside a project
goes through one helper that refuses symlinks and non-regular files (naming the
path, never the content): it opens with `O_NOFOLLOW` and checks the descriptor, with no
earlier look to race. (C) As above: hash decides, redacted copy shows. (D) A config
with errors (or a malformed `.env`) cannot be approved; the report lists them.
(E) `.env` is content-pinned like the config; content decides, so neither file has an
owner check. (F) A foreign `.tau` directory is not a project. (G) ~~`TAU_HOME` or `trusted.json`
writable by group or others refuses all trust operations~~ removed 2026-11-16 (D13
amendment): the user's account is the boundary, so trust does not look at the mode of
`TAU_HOME` or `trusted.json`; tau never changes them. (I) Every project-supplied string in a report or
trust error is shown with control characters (C0, DEL, C1) as `\xNN` escapes. (J) An `OSError` in trust's file
access (a mode-000 `config.json`, `.tau/` or `TAU_HOME`, a read-only `TAU_HOME` that cannot
take the approval) is a `TrustError` naming the path, never a traceback. (K) A record in
`trusted.json` from before `.env`, `.tau/extensions/` or `.tau/SYSTEM.md` was pinned (no
`env_sha256`, `extensions_sha256` or `system_sha256`) is not an approval: the project is untrusted,
and the next approval replaces the record. (L) A symlink, FIFO or oversize file under
`.tau/extensions/`, or a symlinked `SYSTEM.md`, is a `TrustError` naming it (rule B).
(J) `config.json` and `.env` over 1 MiB are an error naming file and size; files are
opened non-blocking, so a swapped-in FIFO cannot hang. (H) A `.gitignore` without a line of exactly `*`,
or with a `!` line, is a `[warn]` in the report, neither blocked nor rewritten.

### parse_dotenv, DotenvError
module `tau._dotenv`; only `DotenvError` is exported · D13 · new

Our own `.env` reader: `KEY=value` lines, optional `export `, `#` comments (a
`#` starts one only at line start or after whitespace, so `K=#x` is `#x`),
single-quoted values literal, double-quoted values with `\n`, `\"`, `\\`,
unquoted values trimmed of a trailing ` # comment`; a BOM is tolerated. Only `\n` (or `\r\n`)
ends a line, so a quoted value may hold `\x0b` or U+2028. A
malformed line is a `DotenvError` naming the file and line, never the value.

### load_config, LoadedConfig
module `tau._startup` · D13 · new

What a frontend calls before its first sample. `load_config(cwd, environ, *, ask,
cli=None)`: `tau_home(environ)`, the user config `<home>/config.json` (absent is
fine; `user_config_path(home)`, in `tau._trust`, is that path or `None`), `find_project(cwd)`, and
for a project `ensure_trusted(root, home, ask=ask)` (no `ask`, no live terminal:
`UntrustedProject`), then the catalog from the approved project text and the
user file (`cli` overrides on top), and the environment from
`project_environment`. Any `ConfigError` or `TrustError` propagates. It returns a
frozen **`LoadedConfig`**: `catalog`, `environ` (the shell environment over the
trusted project's `.env`; the shell wins; pass it to the provider so keys come
from it), `project` (the `Trusted`, or `None`), `home`, and `user`, the **`UserConfig`**
for `Driver(user_config=)` (see *UserConfig*).

### UserConfig
`tau._user_config` (exported) · D1 · new

The one config file τ writes: the user's `<TAU_HOME>/config.json` (decision 4: τ owns it, D13).
A frozen record of the layers a frontend loaded (`home`, the approved `project` layer as a
`LayerText` or `None`, the `cli` overrides), so that after a write it can read them again.
Three operations write. `save_theme(name)` (D23 ruling 3) sets `tui.theme` the same way (read, validate with the loader, atomic write) and returns nothing; it does not know the themes, so whether `name` is one is the caller's (the TUI's theme picker). `save_load(key, on)` (D19 §3) sets `load.<key>` in the user's file the same
way (read, merge, atomic write; the file's other content stays) and returns the catalog, whose
`load` shows whether a nearer layer overrules it; it does not know the sources, so whether `key`
names one is the caller's (`tau ext enable`/`disable`). `save_options(changes, check)` sets `extensions.<name>.<field>` for each
field of `changes` (extension, then field, to JSON value) in the user's file: it reads the file
(`ConfigError`, in the loader's words, if the loader would refuse it; an absent file is `{}`),
sets the fields, merges the layers (`read_models`), calls `check(catalog)` (which raises
`ConfigError` for options the extension's options type refuses), and only then writes
atomically (`tau._trust.write_atomically`, shared with `trusted.json`: a scratch file in the
same directory, flushed, renamed over the file; a new file and `TAU_HOME` are private, `600`
and `700`). It returns the new catalog. Any failure before the rename leaves the file as it
was. The file is re-serialised as JSON with two-space indent: every key other than the ones
written is kept with its value and order, whitespace is not. The project layer has no write:
its path is not a parameter of anything, and an edit τ made would have to re-record the
trust hash, which waits for a trust rule. A `Config` node means this branch; the file means
every session (a node's value still wins on its branch). `UserConfig` is the whole of how τ
reaches the file; the ways in are `tau config set`, `tau ext enable`/`disable`,
`/config <extension> ... --save`, the TUI's *save for every session* and theme picker, and `Cursor.save_options` (see *tau config set*, *tau ext*,
*commandline*, *Handles*).

### select_model, Ask, Pick, terminal_pick, Prompts, prompts
module `tau._startup` (`Ask` is a callable from a question to a `bool`); `terminal_pick` is internal (reach it as `prompts(...).pick`) · D13 · new

`select_model(catalog, requested=None, *, pick)` returns one qualified name:
`requested` (`--model`), else `catalog.default_model`, else a `ConfigError` that
says to pass `--model` or set `default_model`. `start_session` calls it only when one of those
is given: without either a new session starts with no model (D39, proposed, pending John). A name with `:` is exact; a bare
name with one match is that match; with several, `pick` (a **`Pick`**: a callable
from the qualified names to one of them) chooses, and with no `pick` the
`ConfigError` lists them; with none, the `ConfigError` suggests close names
(`difflib`) and lists what exists. `terminal_pick(stdin, stdout)` numbers the
names and reads a number or a name; anything else is a `ConfigError`.
**`Prompts`** (`ask`, `pick`) is what a person can be asked; `prompts(stdin,
stdout)` returns both as `None` unless both streams are terminals.

### tau config check, tau config set, tau trust
`tau.cli` (`main`; the `tau` console script) · D13 · new

`main(argv, *, stdin, stdout, stderr, environ, cwd)` is the `tau` command; each
argument defaults to the process's. Exit status 0 success, 1 a problem, 2 usage
(`tau` alone prints help to stderr, `tau config` alone the help for `config`), 130 Ctrl-C
(no traceback). Anything printed from config data is escaped with `safe_text`. A `ConfigError`, `TrustError`, or
`DotenvError` is one `tau: message` line on stderr and exit 1, no traceback.

`tau config set EXTENSION.FIELD=VALUE ...` writes each into the user's file through
`UserConfig.save_options`, all or none: a value is read as `/config` reads it (`commandline.value`
by the option's schema), an unknown extension or field is a `ConfigError`, and every
extension's options are built with the changes before the file is written. It knows the
extensions a start would load (`load_extensions`: the built-ins, packages and drop-ins, and a
trusted project's own; a failed source is its start error), and checks the user layer by itself
(the project is never written, so it works from any directory, trusted project or not).
It prints `set <assignments> in <path>`, exit 0.

`tau config check` runs `check_config` (with `builtin_providers`) over the user config
and the project config and prints each problem as `file:line:col: severity: message` (the
dotted path before the message when there is no line). The project's problems
are reported even if it is not trusted, each tagged `[untrusted project: ...]`; an untrusted
project is never used, and it is itself an error (startup would refuse it), even with no
config file. A refused file (symlink, not a regular file) is reported under its own path;
`tau trust` shows a malformed `.env`. A trusted one is checked from the approved
text, and its `.env` counts toward unset-variable warnings. Exit 1 if any error,
0 otherwise (warnings print). It then loads the extensions as a start would (`load_extensions`; a
failed source is an error printing the start's message, and a `load` key no source has is a warning
when `false`) and checks the `extensions` options of those it loaded (`option_problems`, so
`extensions.step_limit.limit: 0` is an error).
`--show MODEL` (after a check with no errors; warnings are fine) selects as
`select_model` does and prints the qualified name, then each resolved key, its
value, and `[file or cli or default, group G]`. A literal `api_key` shows as
`(set)`; no key value is ever printed.

`tau trust [DIR]` finds the project by walking up from DIR (a relative DIR is
taken from the working directory; default: the working directory), as startup
does. It refuses `$HOME`, `TAU_HOME`, anything inside `TAU_HOME`, and (when `TAU_HOME`
is named `.tau`) its parent, as the start directory. If no `.tau/` is found it makes
`DIR/.tau/` (mode `700`) and trusts that; a symlinked or foreign `.tau` passed over is
a one-line "no project: ..." error instead. One read: it goes through `ensure_trusted`
with an `ask` that prints the report and says yes. An already trusted, unchanged project
prints `already trusted: <root>` and exits 0; otherwise it prints the report and
`trusted <root>`; it is the explicit command, so there is no y/N prompt. A
config with errors cannot be approved: the report and the refusal go to stderr,
exit 1.

### base_tools (extension)
`tau._base_tools.BaseTools`, key `base_tools` (not exported; `tau ext list` shows it) · D19 · new (Phase 8)

The built-in extension that gives a session the base tools: `tools` is `base_tools()` (the six
tools above), built when the extensions are loaded, in the process's working directory, which the
shared start (`start_session`) has already changed to the session's. It is on like `step_limit`:
off with `load: {base_tools: false}` in the config (`tau ext disable base_tools`), not with
`--no-extensions` (which skips only the discovered sources), and `tau ext list` shows it. It has no options and no
commands and loads before `step_limit`. Its `read` is τ's reference example of a tool that gives a
model an image (D30 §5): a PNG, JPEG, GIF or WebP file comes back as `Outcome.Ok(text, [Image])`,
read whole, up to `max_image_bytes` (`ReadTool(max_image_bytes=)`, default 20 MiB). A user who wants fewer tools turns it off and loads their own
extension (or a drop-in named `base_tools`, which shadows it). A program that builds a `Driver`
itself has no base tools unless it passes `tools=base_tools(cwd)`.

### Attachments (extension), attachment, reference
`tau.Attachments` (`_attachments.py`), key `attachments`, option `limit` · D24 section 5 · new (8E-1)

The built-in extension that makes `@path` in an input name a file. Its `pre_input` rewrites the
draft's text, so the `User` node holds exactly what the model saw (I1): the line, a blank line, then
one block per file named. An **attachment** is `<attachment path="src/main.rs">` and the file's
text `</attachment>` (a `</attachment>` inside the text is written `<\/attachment>`); a **reference**
is `<reference path="/abs/big.log" size="2.1 MB" reason="over the 10 kB limit"/>` for a file over
`limit` bytes (default 10240), not UTF-8 or unreadable, which the model can `read`. A token is `@`
and non-space characters at the start of the text or after whitespace, or `@"a path with spaces"`;
trailing punctuation is stripped one character at a time until a regular file is named; `~`
expands and a relative path is the session's working directory. A word naming no regular file
(missing, a directory, `@alice`) stays text, and a file named twice is attached once. A word that
looks like a path but names none is told to the typing client in a `Notice`. Only input a person
typed (authored by a `Frontend`) is expanded: never what a tool or extension wrote (a sub-agent's
task, a template's body). A file whose bytes are a PNG, JPEG, GIF or WebP image is attached as an
**image** (D31): the draft's `User` body gains it after any images the input had, and the text a
line `[image @shot.png: image/png 640x480]` where a block would be (so `typed` keeps the line as
typed); `limit` does not apply to it, `MAX_INPUT_BYTES` does (a bigger one is a reference), and
the image check after the hooks halts it on a model that does not take images. A template's
arguments (`attached_to`) attach an image file as a file, as before.

### Skills (extension), template, skill, skills list
`tau.Skills` (`_skills.py`), key `skills`, option `advertise` · D24 section 6 · new (8E-1)

The built-in extension for prompt files. A **template** is `NAME.md` and a **skill** is
`NAME/SKILL.md`, in `$TAU_HOME/prompts/` and `$TAU_HOME/skills/` and the same under the trusted
project's `.tau/` (pinned by trust like `.tau/SYSTEM.md`, read from the approved bytes; the project
wins a name). Each is a command `/NAME args` (`/skills:NAME` when another extension has `/NAME`)
whose help is the file's `description` and which sends the expanded text to its cursor as input
authored by `Extension("skills")`. A template replaces `$ARGUMENTS` (the argument text) and `$1`
to `$N` (its words: whitespace splits, `"` groups, `'` is a character; a missing one is empty,
`$$` is `$`) and appends the arguments after a blank line if it has no placeholder; a skill sends `<skill name="NAME" path="/abs/SKILL.md">`, the body, a line
saying a relative path in it starts from the skill's directory (nothing in it is attached), then
the arguments. A file that cannot be used is skipped and named in `Skills.warnings` (one line each: the
start prints them; D24 section 6); only a name two files claim stops the start. The **skills list** is one `System` node, written at a session's
first step when a `read` tool is offered and `advertise` is on, naming each skill that is not
`disable-model-invocation: true` with its description and path; it is then part of the prefix of
the walk. Frontmatter is the YAML block mapping between `---` lines (quoted, folded and block
scalar values; other keys ignored).

### PromptFile, Trusted.prompt_files, _project_read
`tau._prompt_files.PromptFile` (private), `tau.Trusted.prompt_files`, modules `tau._prompt_files` and `tau._project_read` · D24 section 6 · new (8E-1)

A **`PromptFile`** is one template or skill read: `kind`, `name`, `description`, the argument
`hint`, `body`, the `path` of its file and whether the model is told about it (`listed`).
**`Trusted.prompt_files`** maps `prompts/NAME.md` and `skills/NAME/SKILL.md` (paths under `.tau/`)
to the bytes trust approved; they are what the project's `PromptFile`s are read from.
**`_project_read`** holds what every read inside a project goes through: `TrustError`,
`read_regular` (refuses symlinks and non-regular files, unless `follow=True`, which only
`read_prompt_files` passes: prompt and skill files may be symlinks, and `prompt_links` says where
each leads, for the trust report), `read_prompt_files`, and `safe_text`
(moved out of `_trust.py`). **`_prompt_files`** holds `PromptFile`, how a file's bytes become one and
`read_row`, which returns the prompts and every **`Problem`** (a message, and the command name the
file would have had, and whether it is `fatal`: two files claim one name; any other is a warning and the
file is skipped) at once, so the start, `tau trust` and a reload list everything wrong together.
`Trusted.prompt_files` also holds the files that look like a template or skill in the wrong place
(`prompt_candidates`), so they are pinned and are problems.

### hooks (extension), command hook, hooks file
`tau.CommandHooks` (`_command_hooks.py`; `_command_hooks_file.py` and `_command_hooks_run.py`), key `hooks`, option `abort_grace`, off by default · D34 · new

The built-in extension that runs shell commands at τ's hook points, by the convention Claude Code,
Codex and Gemini CLI share. A **command hook** is one such command: it is given an event as JSON on
its standard input, and answers with its exit code (2 blocks, standard error is the reason) or a
JSON object on its standard output. The **events** are Claude Code's names, mapped onto τ:
`PreToolUse` is `pre_tool`, `PostToolUse` and `PostToolUseFailure` are `pre_result` (an `Ok` and an
`Err` outcome), `UserPromptSubmit` is `pre_input` (a `Frontend`'s), `Stop` is `post_step` at the end
of a person's turn, and `SessionStart` and `SessionEnd` are the extension's `start` and `stop`. The
**hooks file** is `hooks.json` in `$TAU_HOME` and `.tau/hooks.json` of a trusted project (the
`hooks` key of a Claude Code `settings.json`: matcher groups of `command` handlers with `timeout`
and `onFailure`); the project's is pinned by trust (`Trusted.hooks_file`, the approved bytes) and is
admin configuration, not an option a client can set (akb #643). A **failure** (it did not start,
timed out, exited other than 0 and 2, or answered with what τ cannot honor) is an `error` notice
naming the command, and at a gate (`pre_tool`, `pre_input`) also a block unless the handler's
`onFailure` is `continue`. Anything Claude Code has that τ does not (events, handler types and
keys, output fields) is refused or a failure naming it; nothing is dropped silently. Not available
on Windows (`CommandHooksUnavailable`). `_trust_report` holds the text the trust report shows of the hooks file.

### rescan (an extension), stdin (a command parameter)
`Skills.rescan`, `tau.commandline.STDIN` · D24 section 6 · new (8E-5)

An extension whose commands come from files may have **`rescan()`**: the driver calls it before it
lists, parses or runs a command, it stats the files and reads again those that changed, and it says
whether its commands changed (then the driver rebuilds them). It is not a timer or a watcher. A
command parameter named **`stdin`** is never filled from the command line: `tau -p` fills it with
standard input, and a command without one refuses input.

### yields (a command), Form.yields
`Form.yields`, extension attribute `yields_names` · D24 section 6 · new (8E-1)

A command that **yields** gives its bare name up: a bare `/NAME` means the commands with that name
that do not yield, and only `/extension:NAME` means the yielding one. If every command with the
name yields, the bare name is ambiguous as before. The `skills` extension's generated commands
yield, so a template cannot take `/model` or `/name`.

### prefix (of a walk)
D24 section 1 · new (8E-1)

The root `Config` and the `System` nodes before the first other message, with any `Config` between
them (a model chosen before the first message; a new session's own config, under its unset root,
D39); it ends at the last of those `System` nodes. It
holds the system prompt, the context files and the skills list, so it is also the prompt-cache
prefix every cursor of a session shares. `/compact`, `/prune` and `/clear` hang their new line
under its last node (`prefix_length`).

### line (a new line), new-line building
`tau._lines` (private: `Planned`, `copy_of`, `prefix_length`, `write_line`, `characters`) · D24 sections 2, 9 · new (8E-3)

What prune and compaction share. A **line** is a walk. To shorten one they write a new line beside
the old: under the last node of the prefix, a chain of `Planned` nodes (a body, and `copied_from`
or `derived_from`), appended without moving any cursor; then the cursor moves onto its last node.
The new line's leading run of `Config` nodes is not copied where it is already there (D39 §3,
proposed 2026-12-12): one node at a time down the chain, an equal `Config` child of the node
above (`equal_child`) is the line's node as it stands, with whatever provenance it has and no
copy mark. `/clear` writes its line the same way.
Nothing is awaited between the first append and the move. The old line stays in the tree, shown by
the tree screen as a folded stub. `characters(body)` is the one count of what a node adds to a
request (text, thinking, call arguments, outcomes; `Config` and `Custom` add none); characters
over four are the estimate's tokens, here and in the tree screen.

### Prune (extension), pruned transcript
`tau.Prune` (`_prune.py`), key `prune`, command `/prune`, option `auto` · D24 section 9 · new (8E-3)

The built-in extension that shortens a conversation without a model. A **turn** is a `User` node
and what is under it up to the next; the latest is turn N. Turns 0 to N-2 become the **pruned
transcript**: `<pruned>`, then per turn `User: text`, `[pruned: M messages, K tool calls]` and
`Assistant: the last reply with words`, then `</pruned>`, a blank line, and the user's text of
turn N-1, all in one derived `User` node. Turn N-1 keeps its replies and calls with outcomes
reduced to `ok` or `error` and no reasoning; turn N keeps its calls and results, without
reasoning; in both, a string argument over 200 characters becomes `[pruned: N chars]`. `Config`
and `Custom` nodes are copied, except that the line's leading `Config` nodes reuse an equal one
already there (see *line*). A conversation with nothing to prune writes nothing. `auto` must
be `false` (automatic pruning is not built). The pruned line ends in an undo marker (D33: `/prune`, returning to where
the cursor was).

### Compaction (extension), head, tail, cut, summarizer cursor
`tau.Compaction` (`_compaction.py`), key `compaction`, options `auto`, `reserve`, `hard`, `soft`, `keep` (unset: 20000 or half the soft limit), `model`, command `/compact [focus]` · D24 section 2 · new (8E-3)

The built-in extension that summarizes a long branch. It has two limits: the **soft limit** (80%
of the hard one) compacts when a turn ends (`post_step`, a reply with no tool call), the **hard
limit** (`context_window - reserve`) interrupts a turn before a sample (`pre_sample`); `/compact`
does it now; `auto` switches off both limits' automatic compaction. The **cut** is where the tail
begins: the earliest `User` or `Assistant` node outside a lump whose nodes cost at most `keep`
tokens, or the newest turn alone if that costs more; the **tail** is from there on and the **head**
is what is between the prefix and the cut. The **summary allowance** is the room a line leaves for
the summary, `min(reserve / 2, 8192)`; a `reserve` under 2 tokens is a `ConfigError`. Before a
summarizer is opened, the prefix and the request's overhead (the `base`), the tail and the
allowance must fit under the limit that called; after the summary, the tail is cut again to what
fits beside it, and a summary no shorter than what it replaces is not written. The summary is
written by a **summarizer cursor**, labelled `compaction:N`: opened at the branch's node, sent the
summary prompt (and the focus), waited for with `rest`, and closed. It is offered the branch's
tools but refused any call, and compaction's own `pre_sample` skips it. With a `model` option it is
opened on a `Config` naming it, a value under the branch's node (a retried `/compact` stands on the
same one). The new line is the head's `Config` copies (those it starts with reuse an equal `Config`
already under the prefix's end; see *line*), the summary as a `User` node by `Extension("compaction")` with `derived_from` the
summarizer's reply (whose reported `output` is the summary's count), a copy of the user message the turn in progress began with if the head held
it, then a copy of every tail node, then an undo marker (D33: `/compact`, or `automatic
compaction (soft limit)` / `(hard limit)`, returning to where the cursor was). Every figure is a
**count** (below): the bill's own where a
report covers it, a **ceiling** where none does. A summarizer that fails, is halted, replies
without text or is cut off fails the step; Esc leaves the cursor where it was and writes nothing;
stopping or closing `compaction:N` fails the hard limit's step. The trigger never reacts to a
provider's "prompt too long"; `/compact`, then a step, recovers.

### convention (clients and extensions may rely on)
`docs/guide/conventions.md` · D33, akb #641 §1 · new (0.18)

A shape τ's built-ins keep stable over what the wire and the extension API already carry (a
`Custom` node, a command's answer), promised to clients and extensions without a protocol change.
A client that does not know one still works: it shows a `Custom` node by its kind, an answer as
text. The first is the undo marker.

### tool_arguments (an extension's)
an extension's attribute `tool_arguments` (name to JSON Schema); `tau._tools.assemble_tools`,
`FunctionTool.add_arguments`, `with_arguments` · D36 §1 · new

Arguments an extension adds to every tool but its own: each is shown to the model as one more
optional property of the tool's schema. A call that names one reaches the extension's `pre_tool`
hook with it in `args_raw`, and the hook takes it out before the tool checks its arguments. A
tool that has the name already, or two extensions adding it, is a `DefinitionError`.

### programmed cursor
D36 §2 · new · no type

A cursor whose every sample an extension answers in `pre_sample` (a reply, or a tool batch), so
no model is asked. Not a kind of cursor: the extension knows its own by its label, and reads its
program from the cursor's reference walk (proposed, D39 §4), never from where it stands.

### Jobs (extension), job, background
`tau.Jobs` (`_jobs.py`), key `jobs`, tools `jobs`, `cancel`, `sleep`, `send`; the tool argument
`background`; `tau._jobs.Job`; labels `job:P:N` · D36 · new · off by default

The built-in extension that runs a call in the **background**: a call made with `background`
true answers at once with a **job**'s label, and runs on a programmed cursor of its own, whose
one-step program is that call. The job is the cursor that carries the label, and what it runs is
read from its reference walk (proposed, D36 §3, D39 §4): another cursor on its line is an ordinary
cursor, and the job's cursor moved elsewhere goes on working. What it answered is sent to the cursor that asked as a message
(`[job:P:N] tool finished:` and the text). A job whose call is `code` is a script running with
no model call; `sleep` waits in it and `send` messages its parent while it goes on.

### parent (of a cursor), `parent` (in a script)
`tau._parents.parent`, `name` · D36 §5 · new

The cursor that started a cursor, read from its label `kind:P:N` (`agent:0:1`, `job:0:1`): `P`.
Nothing else records it. `send` with no `to` sends there, and a `code` script has it as the
variable `parent` (`None` where no label names one). It may be closed. Not a node's parent.

### job, job_called, job_done (nodes)
`Custom` kinds `job` (`tau._jobs.JOB`), `job_called` (`JOB_CALLED`) and `job_done` (`JOB_DONE`) ·
D36 §3, D39 §4 (proposed) · new

A **`job`** node holds a JSON object with `tool`, `args_raw`, `by` (the cursor that asked),
`label`, `state` (the id of the `code_state` node the job's line's scripts start from, fixed
when the call took its turn to start; `null`, or absent in a node written before, for none: they
start empty; D35 §4, proposed) and `reach` (the job's *reach*, the `CallDraft.reach` of the call
that started it; absent in a node written before, or when that call's offer was not narrowed:
every tool, one registered later too; D36 §3, proposed); it hangs under the parent of the reply that made the call, beside
that reply (D36 §3, proposed), `derived_from` the batch that asked. It records the job, an event
on the job's reference walk: the job's cursor is opened on it and refers to an unset `Config`
hung under it, off the job's line, where its configuration branch starts (proposed, D39 §1 and
§4: the line stays configured), and `Jobs` reads it, by the label, from the reference walk of
the cursor that carries the label; standing on it makes no cursor a job. Not a value: one per
job. A **`job_called`** node (its data, the label; not a value) is appended under the job's
reference when `Jobs` answers its first sample with the call, and the reference moves to it: a
mark of one event, kept in the job's configuration branch because that is the part of the
reference walk that is the job's own, and read by no reader of values. A job whose reference
walk has one after its `job` node has made its call, wherever its cursor stands. A
**`job_done`** node, hung beside the `job` node, holds the message that reported the job, or who
cancelled it: a job is over when its `job` node has one.

### ToolCaller, a call within
`tau.ToolCaller` (`tools`, `__call__(tool, args_raw)`, `within(names)`; `tau._tool_caller`),
injected by annotation (`INJECT_CALLER`) · D35 §1 · new

What a tool made from a function calls the step's other tools with. A **call within** runs as a
call of the batch does (the "not offered" check, `pre_tool`, the tool, `pre_result`, the image
rule) and answers the calling tool; nothing is written for it. `tools` are what it can call: the
tools the running call's sample was offered, the running tool among them: its *reach*.
`reach` is the names it may call, or `None` when the running call's offer was not narrowed
(every tool, one registered after it was made too: a hook it installs or a job it starts
records none). `within(names)` is a caller of fewer, dying with it, whose calls of the others
answer `tool not offered: X` (D37 §2, proposed: how a firing reaches only its group's reach). Its call id is the running
call's, `/`, and a count from 1. Aborted with the running call; its progress is shown as the
running call's. Dead once the tool returns (`NotInHook`). A command refuses one.

### CodeMode (extension), code mode, script
`tau.CodeMode` (`_code_mode.py`, `_code_run.py`, `_code_names.py`), key `code`, tools `store`, `code`,
options `seconds`, `state_bytes` · D35 · new · off by default

The built-in extension that lets the model write a **script**: Python source the `code` tool runs
with `exec` on a worker thread, in which each tool a `ToolCaller` can call is a function: always
`tools["name"]` (`tools.name` for an identifier), and the bare name too where the script has it free
(D35; a tool it is not free for is **shadowed**, said once per cursor and on each script that reads
the name bare) (arguments by keyword, or positionally: the required ones in `required` order, then the others in schema order, `tau._code_run.positional`; a `Result` back; `ToolError` for an error),
and `store` and `slots` are Python's own (`recall`, where that tool is offered, answers node ids: D38). The builtins are reduced and `import` finds
`MODULES`; this is not a security boundary. A script that reaches for what it lacks is pointed
to the tool that does it (`_code_names.files_hint`, `name_hint`; proposed, pending John): an
import of `os`, `subprocess`, `pathlib`, `shutil`, `glob` or `io`, or a call of `open`, adds
`files are tools: read(path=...), bash(command=...)` (those of the two it has), and a `NameError`
for a tool's name in another case (`Agent`) names the tool. The call answers what was printed,
then the last expression's value, then a line per thing not kept. Stopped at its next line by an abort or after
`seconds` of its own time (`tau._code_run.OutOfTime`, whose error says how a script waits, `_code_names.wait_hint`;
proposed, pending John): `receive()` does not wait, so a script that calls it is told to call `sleep(seconds)` between
calls (where it has that tool) or use `Bot(on_message=...)` in a background script, and any other
is told of `sleep`, whose time, a tool's, is not counted.

### slot, slots, Result
`Custom` kind `slot` (`tau._recall.SLOT`); `slots[id]` in a script (`tau._code_state.Slots`); `tau._code_state.Result` ·
D35 §3 · new

A **slot** is a `Custom` node holding text the `store` tool was given, hung beside the reply that
made the call: never on the walk, never sent, read by its node id from any branch. `slots[id]` in
a script is the text of node `id`, a slot or any other node of the tree, on any branch;
`id in slots` is whether that node exists, and `slots` cannot be listed (`walk()` can). A **`Result`** is what a tool
function returns in a script: the text (a `str`), and `node`, the id of the `code_call` node that
logs the call; `store` of one returns that id and writes nothing.

### code_call (a node)
`Custom` kind `code_call` (`tau._recall.CODE_CALL`, `call_log`) · D35 §3 · new

The log of one call a script made: a JSON object with `tool`, `args` (the arguments as the JSON
text sent) and `ok` (with `images`, a count), `err`, or `interrupted`. The first hangs under the
`Assistant` node that called `code`, each later one (and each slot the script stores) under the
last. Never on the walk.

### code_state (a node), State, definitions, variables (a script's)
`Custom` kind `code_state` (`tau._recall.CODE_STATE`); `tau._code_state.State`, `latest`,
`latest_node`, `started_from`, `save`, `restore` · D35 §4 · new

What a script left for the next: a JSON object with **`definitions`** (the source of each
top-level `def` and `class` still bound to what it defined, in order) and **`variables`** (base64
of one pickle of every other name; what the script defined or was given is saved by name). Hung
directly under the `Assistant` node that called `code`, only when the call changed it (or
installs a hook; D35 §4, proposed). The next `code` call starts from the
nearest one in its lineage (`tau._recall.lineage`); a `job` node on the way ends the search with
the state it recorded. The `code` calls of one reply run one at a time in the order it lists them
(`CodeMode.pre_tool`, order -1000; a background one takes its turn only to start; D35 §4,
proposed). What does not pickle is not kept and the call says so; reading one
allows only the classes a script's values are made of.

### search (of a session), Index, Tuning, SearchError, word, text (of a node), history (of a node)
`tau_core::search` (`Index`, `Tuning`, `SearchError`, `words`, `text`); `Tree.search(query, at, limit, k1, b)` ·
D38 · new

`Tree.search` returns the ids of the nodes whose text best matches a query's words (BM25), best
first, the newer of two equals first. The **text** of a node, for a search, is a `System` or
`User` node's text, an `Assistant` node's text parts and a `Results` node's outcomes; a `Config`
or `Custom` node has none. A **word** is a run of letters and digits, lowercased, longer than
one character. The **history** of a node is every node reached from it by a parent,
`derived_from` or `copied_from`, a node that was copied forward once, as the copy; with `at`, a
search finds only nodes of its history. An **`Index`** is one tree's words and counts, built
from the tree when a search asks (the nodes added since the last search are read first), kept
beside an open session and saved nowhere. **`Tuning`** is `k1` (1.2) and `b` (0.75), given per
search. Counts are over the whole session whatever part is searched.

`SearchError` is a search's refusal: `Tree(NoSuchNode)` for an `at` that is no node, or `Invalid`
for a number out of range (`k1` finite and at least 0, `b` from 0 to 1, `limit` 1 or more),
which Python raises as `ValueError` naming the parameter, its value and its range. A query with no
words is not refused: it finds no node.

### Recall (extension), recall
`tau.Recall` (`_recall.py`: `Recall`, `Options`, `listed`, `ids`, `snippet`), key `recall`, tool
`recall`, options `k1`, `b` · D38 · new · off by default

The built-in extension whose `recall(query, scope, limit)` tool searches (`Tree.search`) the
`history` of the reply that calls it or the whole `session`, and answers one line per node,
`node ID (kind): excerpt`, without the calling reply. In a script (code mode) `recall(...)`
makes the same call and answers the ids. `tau._recall` also holds what code mode reads of a
node: `text_of` (a slot's and a logged call's text too), `seen`, and `lineage` (a node's walk
and the walks it was made from, nearest first: the order code mode looks for a script's state).

### hook (a script's), `pre_sample(f)`, `unhook(f)`, `messages`, code_hooks (a node), hook group, firing
`tau._code_hooks` (`CODE_HOOKS`, `HOOK_CALL`, `Group`, `groups_on`, `hooks_body`, `hook_names`,
`extend`, `definition_end`, `first_place`, `opened_at`, `new_messages`, `hook_source`);
`CodeMode.pre_sample` · D37, D39 §4 (proposed) · new

A function a script defined and installed with `pre_sample(f)` (or `@pre_sample` on its `def`):
when a sample is due on that cursor and input is new, `code` answers the sample with a call of
`f(messages)`, so no model is asked. The hooks one `code` call installed are a **hook group**
(`Group`): their names, in the order installed, and the id of the `code_state` node the call
left when it ended, which they share (proposed, D39 §4). A call that fails installs and removes
nothing. Installing a name again moves it to the new group; `unhook(f)` removes the name
wherever it is; a group with no name left is dropped. A `code_hooks` node, written as a value
under the cursor's reference, which moves to it, holds every group: a JSON list of
`{"hooks": [names], "state": id, "reach": [tool names]}`; `reach`, the group's *reach* (D37 §1,
proposed), is what the installing `code` call could call, absent in a group written before or
installed where nothing narrowed the offer: every tool, one registered later too. A cursor's hooks are those of the last one on its
configuration branch, so they go where the cursor goes and only cursors that share that branch
have them. A **firing** is the `code`
call `CodeMode.pre_sample` drafts (call id `hook<N>`): it runs each group's hooks, in order, in a
namespace of its own restored from the group's state, whatever the line where the cursor stands
defines, calling only that group's reach (a tool outside it is no function there, and a tool it
calls reaches no more), and answers what they printed and what the last one returned. A hook a
firing installs joins the firing's group and its reach. A group whose saved state
changed gets a new `code_state` node, then a `code_hooks` node naming it, both values under the
reference, which moves there; a firing that changes nothing writes nothing, and a firing writes
no state on the line. `messages` is the input no reply has answered, as `walk()` gives nodes. Not
a real hook: it runs as a tool call.

### bot
D37 §3 · new

A job (D36) whose script installed a hook, with `Bot(...)` or `pre_sample(f)`. `Jobs` keeps its
cursor open while a hook is installed (on its configuration branch: a bot that is moved keeps
it): it receives messages, may start jobs, and is over when its last hook is removed. A hook's
call that fails tells its starter `a hook failed; the bot is still running:` and the error.

### Bot (a script's helper), bot_hook, bot_state, timer (a bot's), tick
`tau._code_bot` (`Bots`, `BotCall`, `BotFailed`, `BOT_HOOK`, `BOT_STATE`, `TICK`, `TIMER`, `RESTART`,
`MAX_FAILURES`, `READS`, `bots`, `bot_helper`, `timer_of`); `CodeMode.start`, `_Session.install`, `remove`, `drop`;
`Jobs` `HOOK_FAILED` · D37 §5 (proposed, pending John) · new

**`Bot(on_message=f, every=g, rate=s)`** in a background script makes its job a bot of plain
functions, as sugar over hooks and jobs. It installs one hook of its own, **`bot_hook`**, a
top-level `def` it writes, which shares the script's variables. A firing of it calls `f(m)`
once for each message that arrived (as `walk()` gives a node: `text`, `sender`, `by`), and
`g()` once if the bot's **timer** sent one or more **ticks** since the last firing. The timer
is a second job the bot starts (`code(TIMER, background=True)`): it sleeps `s` seconds, sends the
bot `tick`, and ends on the first send that fails, when the bot's cursor is not open. The
variable **`bot_state`** holds `rate`, the labels of the bot's timers (a tick is a message whose
sender is the newest of them) and the firings in a row that failed. With `on_message` the script
reads (`job_can_read`), so what the functions start reports to the bot; without it, to the
starter. A result of what the bot started comes to `f` with `sender` its job's label and
`text` the notice without its `[job:P:N] ` (`agent finished:`, `agent:P:K answered:`, then the
answer); `agent(..., background=True)` answers a sentence that starts with the label.
`CodeMode.start` sends each bot `RESTART`, and `bot_hook` cancels the timer a restart
cut off and starts another. A job is a bot's timer (`timer_of`) when it runs `TIMER` for the cursor
it reports to and that cursor is open: `jobs` lists it as `(timer of the bot job:P:N: cancel the
bot, not this)`, and `cancel` of it from any cursor but the bot's is refused, naming the bot. A
timer that ends any other way reports to its bot, which starts another and tells the starter. A
function's state is the script's top-level variables (`global` in it to set one); an attribute
set on the function is not kept, since a def is kept as its source. A function that raises is
reported as `BotFailed` (the function, the error, its line); the third firing in a row that fails
ends the bot (`MAX_FAILURES`).

### reply_to, job_can_read, code_reads (a node), receive(), code_received (a node)
`tau._parents.reply_to`, `reads`, `CODE_READS`; `tau._code_mode.CAN_READ`, `RECEIVED` · D36 §3,
D37 §4 · new

**`reply_to`** of a call is the cursor that what the call starts reports to, the `P` of its
label: the calling cursor if it can read a message (it has a model, or it is a job whose script
set **`job_can_read`**), else that cursor's parent. Whether the cursor is a job and whether it
reads are read from its labels and its reference walk (its configuration branch for whether it
reads; proposed, D39 §4). The variable's value is
recorded when it changes as a `code_reads` node written as a value under the cursor's
reference, which moves to it. **`receive()`** in a script returns and removes
the messages pending on its cursor, logging each as a `code_received` node. It returns at once,
`[]` when none is pending: it never waits.

### sender (of a message), signed
`tau._parents.signed`, `unsigned`, `name` · D36 §5, D37 §2 · new

A message one cursor sends another begins `[sender] `, the sender's label or `cursor N`. A
script's `walk()` and `messages` give it as `sender`, with `text` without it; `None` for a node
no extension wrote.

### walk() (in a script)
`tau._recall.seen`, `author_of` · D35 §2 · new

A script's read of the tree by structure, where `recall` is by words: `walk()` is the walk of the
node that called the script, `walk(id)` the walk to any node, as a list of dicts `{id, kind, by,
text, sender, calls}`. `kind` is `kind_of`, `by` is the author as text (`frontend:NAME`,
`extension:NAME`, `provider`, `tools`, `core`), `text` the node's text, `calls` an `Assistant`
node's calls as `(tool, arguments)` pairs. Plain values, so a script can keep them.

### undo marker, UndoMarker, return_to, reverses, priority (a marker's)
`tau.UndoMarker` (`label`, `return_to`, `reverses`, `priority`, `extra`; `body()`, `of(body)`),
`tau._markers` (`UNDO_KIND`, `MOVE`, `FILE`, `PRIORITY`) · D33 §1 (CV-01) · new (0.18)

A `Custom` node of kind `undo` whose data is a JSON object: **`label`** (what was done, as a
person names it), **`return_to`** (the node going back puts the cursor on), **`reverses`** (the
kind of change, named by its owner: `compact`, `prune`, `clear`), **`priority`** (`move`, the
default: a change to the tree that moving the cursor back reverses; any other name, by convention
`file`, is the owner's to reverse; `PRIORITY` is its form: lower-case letters, digits, `_`, `-`),
and the owner's own keys (`extra`). Written by the extension
that made the change (its `by`). Never sent; decides nothing (core's `deciding` skips it), so a
marker written mid-turn leaves the turn going on. `UndoMarker.of` is `None` for any other body
and `ValueError` for malformed data. A copy on a new line marks the same change.

### Undo (extension), /undo, edit-last (the harness's)
`tau._undo.Undo` (not exported; `shipped("undo")` in tests), key `undo`, command `/undo
[priority] [at] [format]` · D33 §2 (EX-20) · new (0.18)

The built-in, default-on and removable, that walks back from the cursor's node to the nearest
undo marker of the priority asked (`move` unless given), or, for `move`, the last `User` node
(**edit-last**, D23's Ctrl+Z as a command): it goes to the marker's `return_to` (after the
owner's `reverse` for any priority but `move`; refused if the owner cannot) or the `User` node's
parent, as a go-to does (auto-step off; its step ends when it returns, so a cursor put back
mid-turn rests there). A cursor command, so `Busy` unless at rest; `at` refuses
unless the cursor is on that node. Answers text, or with `format=json` `{from, to, marker, label,
user}` where `user` is `{node, text}` (the `typed` line, else the text) for edit-last. A priority
with no marker on the walk is refused saying how the word was read (and which priorities the walk
has markers of); a word that is not a priority, naming the form.

### reverse (an extension's undo hook), Cursor.reverse, REVERSE
`Extension.reverse`, `Cursor.reverse(marker) -> bool`, `tau._protocols.REVERSE`, `reverser_of`,
`Handles.reverser` · D33 §3 · new (0.18)

`async def reverse(self, cursor, marker)`: an extension's reversal of what an undo marker it wrote
marks (a file checkpoint). A driver-level attribute like `commands`, not a hook point: only
`Cursor.reverse(node)` calls it, with a cursor handle bound to the owner and the `UndoMarker`,
and returns whether one did (`False`: the owner is not loaded or has none); `ValueError` for a
node that is not a marker an extension wrote. Not a coroutine function: `DefinitionError` at
build.

### SessionCommands (extension), session, /clear, /branch, /tree, /export
`tau._session_commands.SessionCommands` (not exported), key `session` · D33 §4 (EX-21) · new (0.18)

The built-in, default-on and removable. **`/clear`**: under the last node of the walk's prefix,
a `Config` with the branch's folded settings (`folded`: model and options, each `Config` a delta)
if they differ from those folded along the prefix, then an undo marker (`/clear`); the cursor moves onto it
and rests. One root, and the first request after it is byte for byte a new session's.
**`/branch [label]`**: `open` a cursor at this one's node (a label a cursor has is refused).
**`/tree [at]`**: the tree as text (`tree_lines`, a node summary per line). **`/export [path]
[thinking]`**: `to_markdown` of the walk, without `tau export`'s header; an existing file is
refused, a failed write is `CommandFailed`. No
`/new`: a client's move.

### Count, Basis, ceiling
`tau.Count` (`tokens`, `basis`, `bound`; `upper` is their sum), `tau.Basis` (`reported`,
`rendered`, `calibrated`, `heuristic`, `ceiling`) (`_counts.py`) · D26 sections 1 and 4 · new (8E-6)

A number of tokens and what it rests on. **reported** is a server's bill, or the difference of two
bills whose shared prefix is proved. **rendered**, **calibrated** and **heuristic** belong to a
counter extension: `tokens` makes `heuristic` ones (T3), and nothing makes the other two until the
tokenizer wheel (T4 and later). A **ceiling** is no estimate: the
count's `tokens` is 0 and its `bound` is the node's UTF-8 bytes (text, reasoning, replay data, call
ids, names and arguments, outcomes) plus 16 tokens for the node (`CEILING_PER_NODE`). Counts add:
tokens and bounds add, and the sum is as weak as its weakest part, so a reported bill plus the
ceiling of a new message is a ceiling count with the bill as its `tokens`. An image adds its
**image ceiling** (`ImageRule.tokens(width, height)`, see *ImageRule*) to the bound, never its
base64 bytes. A count is shown by
`tau._counts.show`: the tokens for a reported one, `~` for a heuristic one, `≤` and the `upper` for
a ceiling. Nothing in τ estimates tokens from characters.

### RequestCount, base, lump
`tau.RequestCount` (`total`, `base`, `base_nodes`, `nodes`, `why`) (`_counts.py`) · D26 section 4 · new (8E-6)

What the walk to a node will cost as a request. `total` is the whole: the newest report's `input`
and its reply's `output` plus the ceilings of what came after, or the ceilings of the whole walk
while no reply has reported (and the ceiling of the tool definitions). The **base** is the prefix
and the request's overhead (tool definitions, hidden prompts, per-message overhead), counted as
one: the first report's `input` less the `base_nodes` nodes of the body before that reply (the
first message; a compacted line's summary and copies), a whole lump at its cost and any other
node at the lowest its bytes allow (a base made so has the basis `heuristic`). With no report it
is the ceiling of the tool definitions.
`nodes` has a count for every node that is sent, by id, except those inside a **lump**: where a
second request proves that the first is its prefix, the nodes between the two replies cost the
difference of the two `input`s, held by the first of them, and the others have no count of their
own, so a cut never lands inside one. The newest reply's count is its `output`.

### ImageRule, image_rule, image_tokens
`tau.ImageRule` (`provider`, `cap`; `tokens(width, height)`, `bound`), `tau.image_rule(model)`
(`_counts.py`); the model key `image_tokens` · D26 section 7.3, D30 section 9 · new (TC-05)

How a model's images are counted until a server bills them. The rule is the model's `provider`
setting (the adapter that sends the request; never a guess from the model's name) and its
`image_tokens` (`cap`). `anthropic`: one token per 28-pixel patch, at most 4,784 (Claude's
high-resolution tier; the standard tier's 1,568 is lower, so the higher holds for both), plus the
21 tokens Claude bills around an image in a tool result (measured, not published; D26 section
7.3), added after any `cap`. `gemini`:
the larger of 1,120 (Gemini 4 and 3 at the default and `high` media resolution) and 258 per
768-pixel tile (earlier models; 258 for an image at most 384 pixels a side). Those two are **bound**
(an upper bound for every model they serve). Any other provider, `openai` included (one adapter for
OpenAI and every OpenAI-compatible server), gets an **estimate**: the larger of uncapped 28-pixel
patches and OpenAI's `85 + 170·tiles` after its fit to 2048 and 768, which GPT-4o mini and the
patch-billed models with a multiplier exceed; the meter's `why` then says the images are estimated
and names `image_tokens`. A `cap` makes any rule a bound: the image costs at most the cap, and on
`anthropic` and `gemini` the smaller of the cap and the provider's figure. The TUI's tree, which
knows no branch's model, counts by the estimate.

### Cursor.count, meter
`TreeHandle.count(at=None)`, `tau._meter.Meter`, `Counts` · D26 section 4 · new (8E-6)

`await cursor.count()` is the `RequestCount` of the walk to `at` (default: the cursor's node, a
batch's node for a tool hook; a plain tree handle must say). The **meter** is what core answers
with no counter: it reads the reports in the walk and nothing else. A span it can prove (see
*Span*) is a lump; a copy that holds a whole lump takes its original's
count from the original's walk. Counts are kept by node, since nodes never change: what a
report settles (the nodes before the first report, or from the report before it) is kept by that
report, so the meter keeps as much as the tree has reports, and one measure reads each walk it
needs once. The last `KEPT_WALKS` (16) finished measures are kept too, by their last node, so a
walk asked about again within a step costs nothing and memory stays bounded; `measure` hands out
copies.

### counter, Counter, CountJob, CounterAnswer, TreeHandle.counter
`tau.Counter`, `tau.CountJob`, `tau.CounterAnswer` (`_counts.py`); an extension's `counter`
attribute; `TreeHandle.counter` · D26 section 4 · new (8E-6)

An extension may offer a **counter**, as it offers `tools`: an object with
`count(job: CountJob) -> CounterAnswer`, synchronous and without network IO (the driver runs it in a
thread). The job holds the walk, the model, the tools, the base, the nodes a report already counts
(`known`) and the ones it does not (`unreported`); the answer gives a count for some of those and
a `why`. Core keeps every report: an answer for any other node is a `DefinitionError` naming the
extension. At most one loaded extension may offer one: two in one source are a `DefinitionError`,
and two sources are an `ExtensionLoadError` naming both. `TreeHandle.counter` is the key of the
extension that offers it, or `None`. The built-in `tokens` offers one (see *Tokens*), so another
extension's counter loads only with `tokens` turned off (`tau ext disable tokens`). From T3 the
job also carries `resolved`, the model's settings in the catalog now, and a counter has a second
method, `observe` (see *Observation*); one without it is a `DefinitionError`. From T7 the job also
carries `digest`, the `tools_hash` of the base offer, and an answer may carry **`total`**: the
whole request counted at once (a count call's, see *count call*), `rendered` or `calibrated`
(any other basis is a `DefinitionError`), which replaces the sum of the parts as
`RequestCount.total`. The node counts are unchanged by it.

### Observation, Counter.observe, tools_hash
`tau.Observation` (`kind`, `model`, `resolved`, `walk`, `usage`, `markers`, `tools`, `span`,
`time`) (`_counts.py`); `Counts.observing` (`_meter.py`) · D26 section 4 · new (T3)

What the driver shows the counter of each reply that reports its usage, once the reply is in the
tree and before its `post_reply` hooks: `counter.observe(observation)`, run in a thread. `kind` is
`reply`, or `count_call` for a count call (see *count call*: `usage` is `{"input": N}`, `markers`
empty, `span` `None`). `usage` is the reply's normalized usage,
`markers` its drift markers as text (a window, `n_ctx`, is not one), `tools` the digest of the tool
set its request offered (`tools_hash`: names, descriptions and schemas, whatever their order), and
`span` the proved span that ends at this reply, or `None`. A counter that raises is told to the
clients (`extension 'x' could not observe a reply: ...`) and costs the step nothing.

### Tokens (extension), `/tokens`, ready
`tau.Tokens` (`_tokens.py`), key `tokens`, on by default, command `/tokens`; `tau.Tokenizers` ·
D26 section 6 · new (T3)

The built-in extension that offers the counter. It learns what each model's tokens cost from the
proved spans its replies report and counts with that what no report covers yet: such a count is
`heuristic`, never more than the node's ceiling, and shown with `~`. A model's record answers
only once it is **ready**: ten proved spans since it last changed (five to fit, then five whose
predictions give the bound). Until then every count is the meter's ceiling and `why` says how far
along it is; nothing is counted from a shipped table. Without the tokenizer wheel nothing is
`calibrated` or `rendered`, and every `why` and `/tokens` line ends with `pip install
'ffwf-tau[tokens]'`. `/tokens` prints one line per model the session counted or observed: `a:
heuristic ±6% for new nodes, from 41 replies (...)`, or `a: learning from 4 replies (3 of 10
proved spans since it last changed); byte ceilings until then (...)`. Nothing is read until a
count is asked for and nothing written until a reply is observed, so with `load: {tokens: false}`
no `calibration` directory appears. **`Tokenizers`** is the protocol of what `Tokens` will ask of
the tokenizer wheel (`version`, `count(model, text)`); nothing provides one in this wheel, and
`Tokens(home)` is "not installed".

A count call's observation is kept in memory, not in the record: a count of the same walk with
the same tool set (`CountJob.digest`) answers it as its `rendered` `total`, and `/tokens` adds
`the server counted its last request: N`.

### tokenizers (option), Tokens.configured
`extensions.tokens.tokenizers` (`auto`, `off`, `require`; default `auto`); `Tokens(home,
tokenizers=None, mode=..., importer=...)`, `Tokens.configured(home, extensions)`
(`_tokens.py`, `_tokenizer_wheel.py`) · D26 section 7.2; akb #599, John's ruling of 2026-11-24 ·
new (TC-07)

What `tokens` does with the tokenizer wheel (`tau_tokens`), decided once, when the extension is
built: `import tau_tokens` through `importer`, its `__version__` against τ's, and one count of a
fixed text. **Broken** is any import failure but "not installed", or a wrong count; **stale** is
another version. `require`: absent, broken or stale stops the start (`ImportError`, inside the
`ExtensionLoadError`), naming `pip install 'ffwf-tau[tokens]==VERSION'`. `auto`: absent says
nothing; broken or stale is not used, and the clients are told once (at the first step) with the
same line and the escape (`extensions.tokens.tokenizers=off`); `/tokens` ends with `tokenizers: not
used: ...`. `off`: never imported. `Tokens.configured` reads the option from the config layers, as
a start does. Using the wheel to count is T4's join (TC-02), not built: a wheel found today is
checked, not yet counted with.

### count call, Cursor.count_call, Provider.count_call, TokenCalls (extension), needs_counter
`TreeHandle.count_call(at=None)` (`_handles.py`), `Counts.count_call` (`_meter.py`); a provider's
optional `async count_call(walk, model, tools) -> int | None` (`OpenAIProvider` for llama.cpp);
`tau.TokenCalls` (`_tokens.py`), key `token_calls`, off by default, option `when`; an extension's
`needs_counter` · D26 section 8 · new (TC-07)

A **count call** is the server's own count of the request a walk makes, asked before it is sent.
`count_call` asks the model's provider (with the base offer's tools), shows the answer to the
counter as an observation of kind `count_call`, and returns it; `None` when the provider has no
count endpoint for the model. `OpenAIProvider` counts on llama.cpp only (a server whose `/props`
has `build_info`): `POST /apply-template` with the request body, then `POST /tokenize` of that text
with special tokens added and parsed, which is exactly the `prompt_tokens` the sample reports
(28 of 28 recorded text requests). A walk with an image answers `None`: the template's text holds a
media marker, not the image's tokens. vLLM's `/tokenize` (messages and tools) slots in beside it.
The built-in **`TokenCalls`** makes the call in `pre_sample`, before compaction's hard limit:
`when: straddle` (default) only when the count's interval straddles the hard limit (compaction's,
else the window), `when: always` before every sample. A failed call is told and the sample goes
on. An extension with **`needs_counter`** true is refused, at load (`ExtensionLoadError`) and by
the driver (`DefinitionError`), when no extension offers a counter.

### calibration record, calibration store, Calibration, CalibrationStore
`tau.Calibration`, `tau.CalibrationStore`, `tau.CalibrationError`, `tau.CalibrationNewer`,
`tau.calibration_features` (`tau._core`); `tau_core::calibration`, `tau_store::calibration`;
`$TAU_HOME/calibration/<provider>/<digest>.json` · D26 sections 6.1 to 6.5 · new (T3)

A **calibration record** is what `tokens` has learned of one model (a provider, base URL and
model id): the sums of a least squares fit over proved spans (never text), the weights and
per-node constants fitted from them, the last 200 residuals of its own predictions, its drift
markers, and counts of replies and spans. The **features** of a node (`calibration_features`) are
48 numbers: for each of six **roles** (system, user, assistant, calls, results, thinking) its
text's lowercase, uppercase, digits, other ASCII, whitespace, non-ASCII bytes and words, then one
node count per role; a span's are the sum of its nodes'. The fit is non-negative least squares
pulled toward the **heuristic prior**, which is the ceiling's assumption (one token per byte,
nothing per word): where the spans say nothing, a prediction is the text's bytes, never zero. The
**bound** of a prediction `p` is `ceil(p * q * (1 + 2 / sqrt(n))) + 2`, `q` the 95th percentile of
the residuals' sizes (their largest under 20) and `n` how many there are. A **reset** (a drift
marker that changed, or a **jump**: the residuals' two-sided CUSUM passing its limit) keeps 5% of
the sums' weight and drops the residuals, so the record is not ready again until ten more spans.
The **calibration store** is the directory of records: an observation is folded into the record
on disk under the file's lock (lock, read, fold, write beside, rename), so two processes lose
nothing of each other's; files are mode 600. A record a newer τ wrote is `CalibrationNewer`, a
file that is not a record `CalibrationError`; both are left as they are, counting goes on by
ceilings, and `tau tokens reset MODEL` removes one.

### tau tokens
`tau tokens show [MODEL]`, `tau tokens reset MODEL` (`_tokens_cli.py`) · D26 section 6.3 · new (T3)

`show` lists every record under `$TAU_HOME/calibration` with how it counts, or prints one model's
in words (its file, spans, how it counts, its per-node constants and drift markers); `reset`
deletes one model's record. `MODEL` is a model's name in the config. Both work whether or not
`tokens` is loaded. `fetch` is D26 T4's.

### Span, proved span, SpanProof, TreeHandle.spans
`tau.Span` (`nodes`, `cost`, `proof`), `tau.SpanProof` (`cache`, `slot`, `prefix`) (`_counts.py`);
`TreeHandle.spans(at=None)` · D26 section 3 · new (T2)

A **span** (of a walk; not a `tracing` span, below) is the nodes added between two consecutive
requests: the first request's reply, then the inputs before the second request. Its cost is the
second bill's `input` less the first's, and that is exact only if the first request is a prefix of
the second as the server sees it. A span is **proved**, and is a lump with a `reported` count, in
one of three ways: **`cache`**, the second reply reports `cached` equal to the first's `input`,
or to the first's `cached` plus `written` (Anthropic, where τ marks the last block of every
request for caching, and bills a few tokens after that block outside the cache); **`slot`**, llama.cpp's
`timings` say the second request read at least the whole first request from its slot (`cache_n` of
the second is no less than `prompt_n + cache_n` of the first; more is usual, since the slot also
holds the reply it generated); **`prefix`**, the second reply's `meta.sent.extends` names the first
reply (see *Rendered*). In every case no other reply may sit between the two, and the second bill
may not be smaller than the first. `cursor.spans()` lists the spans the walk's own replies prove,
oldest first; a span a copy inherits from its original is in `count`, not here. Proved spans are
the only data the `tokens` built-in learns from.

### Rendered, Provider.render, meta.sent, byte prefix
`tau.Rendered` (`url`, `body`, `messages`, `nodes`, `fixed`, `extends`) (`_protocols.py`);
`OpenAIProvider.render`, `GeminiProvider.render`; a reply's `meta.sent` · D26 section 3.1 · new (T2)

A provider **may** have `render(walk, model, tools) -> Rendered`: the request `sample` would send,
without sending it or reading a key. `messages` is each message of its conversation as the text
it is sent as and `nodes` the ids of the nodes each came from; `fixed` is the rest as one text
(the URL, the model, the system text, the tools, the options). Request A is a **byte prefix** of
request B when their `fixed` are equal and A's messages are B's first ones. A provider that
renders builds its request with `render` and stamps the reply: **`meta.sent`** is `{messages,
fixed, chain}` (how many messages, a digest of `fixed`, a digest of the messages), and
**`extends`**, the id of the reply before it on the walk, when that reply's own stamp shows its
request to be a byte prefix of this one. The proof is made once, from the bytes sent, when they
are sent; the meter only reads it. Anthropic does not render: its cache report proves its spans.

### usage facts: reasoning, tool_prompt, written_1h
keys of the normalized `meta.usage` · D26 section 2 · new (T2)

Each is absent when the server does not report it. **`reasoning`** is the part of `output` that
was thinking (Anthropic `output_tokens_details.thinking_tokens`, OpenAI
`completion_tokens_details.reasoning_tokens`, Gemini `thoughtsTokenCount`). **`tool_prompt`** is
the part of `input` a built-in tool's use added (Gemini `toolUsePromptTokenCount`; Gemini's
`input` is `promptTokenCount` plus it, so `input` still counts every prompt token).
**`written_1h`** is the part of `written` kept for an hour (Anthropic
`cache_creation.ephemeral_1h_input_tokens`), priced at `price.cache_write_1h`. llama.cpp's
`cached` is `timings.cache_n` when its `usage` has no cache count. A nested count that is there
and is not a non-negative integer drops the whole `usage`, as a bad cache count does, and so does
more `written_1h` than `written`.

### drift marker, meta.server, meta.timings
a reply's `meta` · D26 section 2 · new (T2)

A **drift marker** is something a reply's `meta` says about which model and server answered,
whose change means earlier calibration may no longer hold: the served model id (`model`),
`system_fingerprint`, and for llama.cpp **`meta.server`**: `build_info`, `n_ctx` (the window a
slot really has), `template_sha256` (a digest of its chat template) from `GET /props`, and
`model_size`, `n_params` and `n_vocab` from `GET /v1/models`. The OpenAI provider asks both once
per `base_url` for each provider it builds, before the first sample there; a server that answers
`/props` with anything but llama.cpp's page (a 404) is "not llama.cpp", is not an error and is not
asked again, and one that could not be reached is asked again by the next sample.
`OpenAIProvider.chat_template(base_url)` is the template text it read. **`meta.timings`** is
llama.cpp's `timings` object as sent (`prompt_n`, `cache_n`, the speeds), which proves `slot`
spans.

### provider fixture, record_provider.py
`scripts/record_provider.py`, `tests/fixtures/providers/<family>/<case>/`,
`tests/providers/replay.py` · D26 section 10 · new (T2)

A **provider fixture** is one recorded conversation with a real server: every request and
response in order (`NN.request.json`, `NN.response.json`, `NN.response.body`), how to run it again
(`case.json`: the model settings, the system text, the scripted turns, the **table tool** that
answers from a table) and what τ computed (`expected.json`: each reply's normalized usage, stop
and finish reason). The script's docstring is the format's spec. It writes nothing unless the run
succeeded and no file holds the key: request and response headers are kept by whitelist, secret
query parameters are stripped, and a key found anywhere in what would be written fails the run.
The families are `anthropic`, `openai`, `gemini`, `openrouter`, `mistral` (OpenAI-compatible),
`llamacpp`, `vllm` and any number of `oaicompat-<name>`. A replay runs the case offline through the same provider; a family
with no fixture is skipped by its tests with the command that records it. A body written by hand
is **synthetic**, lives in a test file, and is never under `tests/fixtures/providers/`.

From TC-01 a case is one **scenario** of the recorder's list (`SCENARIOS`, `--scenarios-list`):
`turns` (and its rounds `turns-2`, ...), `tool-image`, `length` and `counted` through the driver,
and the **raw** ones it builds by hand for what the provider never sends (`user-image`,
`nonstream-text`, `nonstream-tools`, `error-bad-request`, `error-overflow`, Gemini's
`builtin-tool`), and Anthropic's `cached` (`turns` over a system text past the minimum cacheable
prompt, then a turn after the gap). `case.json` names its `scenario`; a raw case has `raw` (`stream`, `adapter`: whether
the provider reads its response, `error`: whether the server was meant to refuse it), and
`expected.json` has `error`, the `SampleError` a refused one gives; a refusal with a status
outside the scenario's (no credit, no model, a rate limit) is a failed run, not a fixture. `record_provider.py all` records
every scenario of every family the **keys file** (`~/.config/tau-fixtures/keys.env`, `--keys`)
sets up and says which it skips; `--dry-run` prints the plan, its token estimate and cost. Beyond
the key's value, a file is refused when anything in it is shaped like a key or an auth header, and
a local server's origin is written as `http://<family>.invalid`; `tests/providers/
test_fixture_secrets.py` holds every committed file to its own list of shapes.

### Permissions (extension), rule
`tau.Permissions` (`_permissions.py`), key `permissions`, options `ask`, `allow`, `deny` · D24 section 7 · new (8E-4)

The built-in extension that asks before, or refuses, a tool call. A **rule** is `TOOL` (every call
of the tool) or `TOOL:GLOB` (`bash`: the command; `fetch`: the host of the `url`, ignoring case, as the tool reads it, so
`docs.python.org@evil.com` is `evil.com`, and `always` saves `fetch:HOST`; `read`, `write`, `edit`, `grep`, `find`: the
`path`, and `grep`'s `files`; a tool from an extension takes only the bare form), the glob being `fnmatch`'s, case
sensitive, over the whole `bash` command, or over a path as written and as resolved (against the
session's working directory, symlinks followed; `deny` and `ask` fire if any named path matches,
`allow` needs every one to, resolved; a glob that starts with a relative name starts in the working
directory; for `deny` and `ask` the glob's directories are also made real, so `/etc/*` meets what
lands in `/private/etc` on macOS, and there `deny` and `ask` ignore case in a path (`FOLDS`: a macOS
volume folds it), while an `allow` is never widened by a link or a fold; on Windows a path glob is
refused where it is configured, since how one meets a Windows path is not decided, and only the
bare `TOOL` works; a search whose root lies inside a `deny` glob is refused, and any other `grep` or `find`
is given the `deny` patterns about it as `exclude`, so the tool leaves out the paths they match,
symlinks followed, and says how many (an `ask` still fires when the root could hold the pattern); a `read` deny with a glob guards `grep` too). The extension
is an example guardrail for the file tools, not a security boundary; `bash` is out of its scope
and enforcement belongs at the OS level. Any other text
is a tool's whole name. A `bash` rule names the tool only (a pattern over a command's text is easy
to step around): in `deny` and `ask` it is `bash`, and in `allow` it is `bash` or `bash:COMMAND`,
one exact command (what `always` saves; `*` `?` `[` written `[*]` `[?]` `[[]`); one with a wildcard
is refused where it is configured, as an invalid rule is. A rule naming a tool no extension
provides is a `ConfigError` (at the start, and from `/config`); a built-in's tool that is not
loaded (`agent`, or `bash` on Windows) is known. A `pre_tool` hook checks `deny`, then
`allow`, then `ask`; a call no rule matches runs, and with no rules configured nothing is ever
asked. An `ask` match holds the cursor with a question, `TOOL: ARGUMENT` (a line per resolved path) and `(ask rule: RULE)`,
answered `yes`, `always` (run it and append its exact rule to the user's file's `allow`; for a call
with malformed arguments, run it once and save nothing) or `no`;
`no`, a decline, an abort or a go-to give the call `Err("the user refused this call")`. A `deny`
match gives it an `Err` naming the rule. Not a sandbox: a later extension's `pre_tool` can change the
outcome.

### Agents (extension), sub-agent, agent tool
`tau.Agents` (`_agents.py`), key `agents`, options `model`, `tools`, tool `agent(task, to=None)` · D24 section 8 · new (8E-4); on by default and labelled `agent:P:N` (0.18)

The built-in extension, **on by default** since 0.18 (`load: {agents: false}` or `tau ext disable
agents` removes the tool), that gives the model one tool. A call opens a
**sub-agent**: a cursor at the end of the session's prefix (a fresh context sharing the cache
prefix; a `Config` naming the model first when it differs), labelled by the **agent label**
`agent:P:N`, sent the task as
input, waited on with `rest`, and closed when it has answered; the result is `agent:P:N answered:`
and its final reply text. `to="agent:P:N"` reopens that closed agent and sends it a follow-up. An
ending other than `Done`, or a reply that asks for tools, is a `ToolError` naming the agent. Its
cursor is offered the `tools` option's tools, or all but `agent`: the tools are the **`agent` node**
(D39, proposed), a `Custom` node `{"tools": [...]}` that the agent cursor's reference names, read
from its configuration branch at each sample, so a restart keeps them and a cursor with no such
node there is not an agent. Aborting the calling cursor
cancels the call, whose `finally` closes (and so aborts) the agent.

### Mcp (extension), MCP server, MCP tool name, McpServer, McpConfigError, mcp files
`tau.Mcp` (`_mcp.py`), key `mcp`, command `/mcp`; `tau.McpServer`, `tau.McpConfigError` (`_mcp_config.py`); `_mcp_client.py`, `_mcp_process.py` (private) · D24 section 12 · new (0.18)

The built-in extension, **off by default**, that offers the model the tools of the user's **MCP
servers** (Model Context Protocol), and with none configured does nothing. The **mcp files** are
`$TAU_HOME/mcp.json`, the trusted project's `.mcp.json` (Claude Code's) and `.tau/mcp.json`
(both pinned by trust, `Trusted.mcp_files`), in the `mcpServers` shape other clients write; for
one name the nearest wins whole (`.tau/mcp.json`, `.mcp.json`, the user's), and `"disabled": true`
turns a server off; **`TAU_MCP_CONFIG`** (`tau._mcp.CONFIG_VARIABLE`) names more files, nearest of
all (how tau-acp passes an editor's servers). `${VAR}` and `${VAR:-default}` are replaced from the environment τ reads keys
from. An **`McpServer`** is one server to start: `name`, `origin` (its file), `transport`
(`stdio`: `command`, `args`, `env`; `http`, streamable HTTP: `url`, `headers`); `env` and `headers`
are never shown. **`McpConfigError`** (a `ValueError`) names every file or server that cannot be
used now only for a file `TAU_MCP_CONFIG` names that is not there; a file or server the
configuration cannot use is skipped and named in `Mcp.warnings`. `start` starts every server at
once and returns when each has listed its tools, within the start timeout less 1.5 s; one that
fails or is too slow is skipped (`Mcp.failed`, its reason), said on stderr, and told as a
*standing notice*: τ starts without it. Each
tool is offered as its **MCP tool name**, `mcp__SERVER__TOOL` (the tool's name reduced to
`[A-Za-z0-9_-]`, at most 64 characters; a server's name holds no `__`). A server's
`list_changed` lists it again and `reassemble`s; one that exits is an `error` notice and its tools
answer `Err`. A server that wants OAuth is signed in to with `/mcp_login` (the next heading). `_mcp_client` is the JSON-RPC client (from tau-acp), `_mcp_process` a stdio server's
process and its group, signalled through a pidfd where there is one.

### MCP sign-in, token file, McpOAuth, Challenge, Endpoints, Registration, Tokens, DeviceCode, Grant, TokenStore, Authorization, Loopback
`/mcp_login`, `/mcp_logout`; `tau.McpOAuth` (`_mcp_config.py`); `_mcp_oauth.py`, `_mcp_auth.py` (private) · D24 section 13 · new (after 0.18)

An HTTP MCP server that answers 401 and has no `Authorization` among its `headers` **needs a
sign-in**: `mcp` lists it as failed with that reason, as a `warning`. `/mcp_login SERVER [how]`
signs the person in with OAuth through its cursor's questions and starts the server;
`/mcp_logout SERVER` forgets the tokens and stops it. **`McpOAuth`** is a server's `oauth`
settings (`client_id`, `client_secret`, `callback_port`, `scope`, all optional): the client the
user registered themselves. In `_mcp_oauth` (requests only): a **`Challenge`** is what a 401 or
403 said (`WWW-Authenticate`); **`Endpoints`** the authorization server discovered for a server
(issuer, token, authorization, registration and device endpoints, the `resource` and `scope` to
name); a **`Registration`** the OAuth client τ is there (`client_id`, `redirect`, a secret if
any, and the `auth_method` it says who it is by at the token and device endpoints); **`Tokens`** an access token and its refresh token; a **`DeviceCode`** one RFC 8628
authorization; `OAuthError` a failed step, `NotTheAddress` a pasted answer that is not this
sign-in's, `Refused` an authorization server's OAuth error (`invalid_client` or `unauthorized_client` from
a client τ kept drops it and runs the sign-in's steps once more (`_Forgotten` is the private
signal that says so, from the steps to `sign_in`): a `Source` says where the client
came from, `configured`, `kept` or `registered`). In `_mcp_auth`: a **`Grant`** is what τ keeps for
one server address (endpoints, registration, tokens or `None` once signed out); the
**`TokenStore`** is the **token file** `$TAU_HOME/mcp-auth.json` (mode 0600, keyed by address,
changed under an advisory lock on `mcp-auth.json.lock` beside it), or memory when `Mcp` is given
no `auth_file`; an **`Authorization`** is one HTTP
server's standing (`unreadable` is the `OAuthError` its start kept when the token file could not be
used, said in the 401 refusal that follows, and cleared by a sign-in or sign-out): fixed (its `headers` set `Authorization`), unsigned, granted (the grant held in
memory, its token sent with no file read) or needed (it refused: the `challenge` and any step-up
`scope` wait for `/mcp_login`), and it renews the token on a 401 (the file is read then, never per
request; its tokens are kept only if the grant stored is still the one the renewal began from,
and a sign-in or sign-out waits for a renewal under way); the **`Loopback`** is the listener at the redirect address
`http://127.0.0.1:PORT/callback`; `How` is `auto`, `device` or `browser`; `SignInCancelled` a
declined question. In `_mcp_client`: `McpUnauthorized` (a refusal with its `Challenge`) and
`McpSignIn` (a start that failed for one).

### inherited environment (of a stdio MCP server)
`tau._mcp_process.INHERITED_ENVIRONMENT`, `environment` (private) · D24 section 12 · new (0.18)

The variables of τ's environment a stdio MCP server's process gets: `HOME`, `LOGNAME`, `PATH`,
`SHELL`, `TERM`, `USER` (Windows: `APPDATA`, `HOMEDRIVE`, `HOMEPATH`, `LOCALAPPDATA`, `PATH`,
`PATHEXT`, `PROCESSOR_ARCHITECTURE`, `SYSTEMDRIVE`, `SYSTEMROOT`, `TEMP`, `USERNAME`,
`USERPROFILE`), the MCP Python SDK's `DEFAULT_INHERITED_ENV_VARS`; a value that is a shell function
(`()…`) is not passed. The server's `env` goes over them, and is the only way any other variable,
a key above all, reaches it.

### whole start (of a process in a session of its own)
`tau._process_start.start_whole`, `finish` (private); used by `_command_hooks_run`, `_mcp_process.spawn` and `Mcp.start` · D24 section 12, D34 · new (0.18)

asyncio starts a process, then connects its pipes over several turns of the loop; the process
runs meanwhile and may already have started children. A cancellation in that time would have
asyncio kill the process alone (SIGKILL to its pid, not its group), leaving its children running.
`start_whole` lets the start complete and then ends the whole process group the caller's way (a
hook command's `terminate`, an MCP server's `stop`), and the cancellation goes on; a start that
failed started nothing, and the cancellation goes on with its error as the cause. The cleanup
runs to its end through further cancellations (`finish` waits for a task and swallows none for
good: the cleanup raises the first cancellation again, and `Task.cancelling` counts them all). A
cancelled (or failed) `Mcp.start` likewise ends every server start, stopping each server that
had started, from its first wait until it keeps the servers: a start the timeout already
cancelled is not cancelled again mid-cleanup, and both waits are `asyncio.wait`, which leaves
the starts running when it is cancelled, where `gather` would cancel them.

### standing notice
`Hub.stand`, `Hub.forget_standing` (private); `TreeHandle.tell` from a `start` · D24 section 12 (amends D32 §2, §4) · new (0.18)

A notice to every client that an extension's `start` tells. A start runs before any client is
connected, so the hub keeps it and sends it to each client that connects, after its snapshot
(`Commands`, the views, `Labels`), until that extension is stopped (a reload forgets it). It is
an ordinary `Notice`: no wire change. `mcp` reports a server that did not start this way.

### mcp__SERVER (a permission rule)
`tau._permissions.MCP_PREFIX`, `Rule.names` · D24 sections 7 and 12 · new (0.18)

A rule whose tool is `mcp__SERVER` (no further `__`) matches every tool of that MCP server as well
as a tool of that exact name. A rule naming any `mcp__` tool is never reported as naming a tool
no extension provides: a server's tools are listed only once it runs.

### Fetch (extension), fetch tool, readable, NoText
`Fetch` (the package `_fetch/`, private, with its settings file `settings.py`; not exported), key `fetch`, no options, administrator keys `allow_private` and `timeout`, tool `fetch(url, max_chars=20000, start=0)`, `readable` and `NoText` (`_html_text.py`, private) · new (0.18); guide: "Reading the web and searching it" in `docs/guide/built-ins.md`

The built-in extension, **on by default**, that lets the model read the web. One GET with a
`User-Agent` naming tau and an `Accept` that prefers Markdown, under fixed limits (10 s to connect, 60 s
in all, 5 MiB of body, 20 MiB for an image, 5 redirects: its settings file); `fetch.timeout` is the one
an administrator sets in a config file. HTML becomes Markdown by `readable(html, base_url)` (standard library only: the page's `main`,
its only `article`, else its body, without navigation, footers, sidebars, scripts, styles, forms'
controls and hidden elements; `NoText` if nothing is left, as for a page built by script); text, JSON and
XML come back as they are by their charset; an image comes back as the tool's image (D30) for a model
that takes images and as one line for one that does not; a PDF or other binary is an error naming the
type. A long answer is cut at `max_chars` (at most 200000) and says `call again with start=N for more`;
a text body over 5 MiB is cut and says so. A redirect to the same host is followed, one to another host is
answered, not followed, so each host is a call the permission rules see. A host that is, or resolves to,
a non-public address is refused (each hop too) unless `extensions.fetch.allow_private` is `true`;
the name is looked up before the request and again by it, so it is a guard and not a sandbox. The text is
marked untrusted once, ahead of it. `host_of(url)` is the host as the request reads it, shared with
`Permissions`.

### Search (extension), search tool, provider
`Search` (`_search.py`, private; not exported), key `search`, no options, tool `search(query, limit=5)` · new (0.18); guide: "Reading the web and searching it" in `docs/guide/built-ins.md`

The built-in extension, **off by default** (`tau ext enable search`), that lets the model search the web
through a **provider** the administrator chose: `brave` (the default; key in `BRAVE_API_KEY`),
`marginalia` (`MARGINALIA_API_KEY`) or `searxng` (an instance at `base_url`, no key). The answer is a
numbered list of title, address and snippet (markup removed) under the untrusted notice; at most
`limit` results (1 to 20). It is built from its administrator keys and the environment. When its key
is not set it is built without its tool and with a `warnings` line naming the variable, which its `start`
says on stderr and as a standing `warning` notice, and `tau ext list` shows; a wrong constant stops the
start. A rejected key, a rate limit and any other failure are tool errors that never hold the key (a
provider's text is quoted with the key's value replaced). The provider's table (`_Provider`: its address, its key variable and
its way of asking) and `Hits` (a provider's answer: `(title, url, snippet)` for each result) are private.

### warnings (an extension's), warn and start
an extension's optional `warnings` attribute; `extension_warnings` (`_protocols.py`, private) · D24 sections 6, 9 and 12 · new (0.18)

One-line strings an extension sets when it is built, each saying what it loads without because
something outside τ's files is missing or broken (a skill file it cannot use, an MCP configuration
it skipped, `search`'s key not set): it **warns and starts**, where a mistake in a file raises and
stops the start. Any extension may have them; `check_extensions` refuses one that is not a list or
tuple of strings (`DefinitionError`). The start prints each (`tau: LINE`), `tau config check` lists
them, and `tau ext list` shows them as the source's `detail`; `tau ext enable` prints them. They are
read when the extensions are built, so what only `start` finds (an MCP server that does not start)
is the extension's to report then, on stderr and with a standing notice (`tell` from `start`).

### administrator keys (an extension's), `administrator_keys`, `tau.constants`
`tau.constants(extensions, name, known)` (`_constants.py`); an extension's `administrator_keys` · D32 section 4, akb #643 · new (0.18)

What an administrator sets for an extension per machine or project, and a client must not (#643:
"anything a client shouldn't configure is hard-coded or read from a config file of constants, never
exposed as options"): keys of `extensions.NAME` in a config file, for an extension that declares
them as **`administrator_keys`**, a mapping of each key to its type (`bool`, `int`, `str`). The
extension reads them when it is built, with `constants(loaded.catalog.extensions, NAME,
administrator_keys)`, which raises `ConfigError` naming the key for another key or a value of
another type. Declaring them is what makes the harness treat the object as no mistake: no "has no
options" warning, and `tau config check` and a start report a key or type that `constants` refuses.
`tau config set NAME.KEY=VALUE` writes one to the user's file (the command line is the
administrator's); `--set` refuses one (the extension is built before it applies), and a client's
`/config` cannot reach one: none is in the `config` form. An extension has options or administrator
keys under `extensions.NAME`, not both (that object is its options when it has `options`); one that
needs both keeps the administrator's values in its *settings file*. `fetch` has `allow_private` and
`timeout`; `search` has `provider`, `api_key_env` and `base_url`. Like `order` and the start and stop
timeouts they are the administrator's; unlike them they are the extension's own. A key never goes in a
config file: `api_key_env` names the variable.

### agent label (`agent:P:N`), sub-agent parentage
the label of a sub-agent's cursor · CV-04 (D32 section 5, docs/guide/conventions.md) · new (0.18)

`P` is the id of the cursor it reports to (`reply_to`: the cursor whose `agent` call opened it,
or, when that is a job that cannot read, that job's parent) and `N` counts that cursor's agents from
1 (the first `N` no label has, for that `P`). A client groups a cursor under its parent by reading
the label, `^agent:(\d+):(\d+)$`: the parent is on neither `CursorView` nor the wire as a field
(PC-06 was rejected for this). Agents do not nest, so `P` is never itself an agent. `to=` continues
an agent under its first label; the parent never changes.

### usage contract (`Assistant.meta.usage`), `/usage json`
`Body.Assistant.meta`'s `usage` object; the command `usage` with `format=json` · CV-02 (D32 section 5, docs/guide/conventions.md) · new (0.18)

What a client may read from each reply it holds: the normalized `usage` object of D26 section 2
(`input`, `output`, and `cached`, `written`, `written_1h`, `reasoning`, `tool_prompt` when the
server reported them), summed over the replies `counted` says count. It carries tokens, never
money: cost needs the price, so `/usage json` (or `/usage format=json`) answers
`{"models": [row, ...], "total": row, "cost_complete": bool}` with each cost an exact decimal
string, or `null` for a model without a price. The row fields are in `docs/guide/conventions.md`.

### PlanMode (extension), plan mode, `/plan`
the speculative example `examples/speculative/plan_mode.py` (`extensions = [PlanMode()]`), key `plan_mode`, option `mode` (`act` | `plan`), command `/plan [task]` · example; a built-in on master during 0.18 development, held back from 0.18.0 (leaving the mode by hand needs more design)

An example extension, **inert until `/plan`**, for planning before acting; it is not a built-in.
**Plan mode** is the option `extensions.plan_mode.mode` on a branch (a `Config` node, so it follows
the branch and survives a reload). In it, `pre_sample` briefs the model once (a `User` node by the
extension) and sets `subject.tools` to the read-only tools the driver has (`read`, `grep`, `find`,
`fetch` and `bash`); the driver refuses a call to a tool not offered (*tool not offered*), and
`pre_tool` (order -101, `GUARD - 1`, so before `permissions` asks) refuses any `bash` command
outside a fixed list of read-only commands, that chains, redirects or substitutes, that has an argument in
`REFUSED_ARGUMENTS` (`--output`, `--ext-diff`), or whose arguments are not an object with a string
`command`; the cursor shows `plan mode`; and a reply that ends in `Stop.End` asks
`approve | revise | reject` (approve leaves the mode, writes the approval and turns auto-step on).
What is read-only is constants of the module (`READ_ONLY_TOOLS`, `READ_ONLY_COMMANDS`,
`REFUSED_ARGUMENTS`), not an option (a client's `/config` must not widen it). A guard, not a
sandbox.

### settings file (an extension's)
a module of constants in an extension's package, such as `tau/_fetch/settings.py` · 0.18 · new

The convention for what an administrator may change and a client may not: a module of plain
assignments, each with a docstring saying what it is and what a change does, that the extension
reads where it uses them (`settings.MAX_BODY`). A client configures *options*, which are on
the wire (`/config`); an administrator changes a settings file by editing it, in a copy of the
package that shadows the original as a drop-in (D19). It is no new mechanism: just a module.

### BashGuard (extension), bash guard
built-in `bash_guard` (`_bash_guard.py`; not exported), options `patterns`, `allow`, `unattended`, `wait`; off by default · 0.18 (from `examples/speculative/bash_guard.py`)

The built-in extension that asks before a `bash` call that matches a pattern for a command that
prints a lot (`pre_tool`, `reject | allow | always | truncate`). `always` appends the pattern to
the user's file's own `allow` (`save_options`); `truncate` rewrites the call's `command` to pipe
through `grep -e PATTERN | tail -n 200` and the result starts `[bash_guard ran: ...]` (the tree
keeps the model's own arguments). A question nobody answers within `wait` seconds, or that is
declined or aborted, is decided by `unattended`; an abort never runs the command. `tau -p` never
waits: its `--answer` or `--decline` rules answer the question, or the run stops at it. `wait`
must be more than 0.

### Router (extension), `!model`
built-in `router` (`_router.py`; not exported), options `when`, `use`, `enabled`, `once`, command `/route`; off by default · 0.18 (from `examples/speculative/router.py`)

The built-in extension that picks the model for a turn at `pre_input`: a `!model ` prefix naming a
configured model (`cursor.models()`) is stripped from the text and decides; else the first regex
of `when` that matches picks the model at the same index of `use`. A change sends a `Notice` to every
client (`now on MODEL (WHY)`). Proposed 2026-12-12, pending John: it overrides the model **at the
level where it is decided** (D39 section 3, "An override records what it replaced"), and writes
nothing where the model in force there is already the one chosen. For a cursor that follows its line
it writes a `Config` node and a `Custom` node of kind `route` on the line, before the `User` node:
the route belongs to the line. For a cursor with a model of its own (`/cursor_model`) it appends the
model to the cursor's configuration branch under its reference, as `/cursor_model` does, then the
`route` node, and moves the reference: section 3 places the model on the line before the sample,
and the route follows the cursor wherever it is moved. There the `route` node is a mark of one event,
as `job_called` is; no reader of values reads it.

A `route` node's data is `{"model", "why", "was", "on"}`: the model chosen, why (`/REGEX/` or
`prefix`), what it replaced (`was`: the model in force at that level, `null` for none), and the level
(`on`: `"line"` or `"cursor"`). `once`, after the turn's last reply, reads the router's newest `route`
node on the line and on the configuration branch, and puts back `was` at its level (on the line a
`Config` that clears the model for `null`; on the cursor a model appended under the reference, which
is not moved back). It puts back only what the router changed: only while the `Config` written with
that route still decides the model at its level, so after a `/model`, a `/cursor_model` or a putting
back it writes nothing. A `route` node without `was` (written before 2026-12-12) records nothing to
put back.

### tool not offered
`Err("tool not offered: X")` · D24 section 8, driver · new (8E-4)

A call to a registered tool that the sample which made it was not offered (`subject.tools` after
`pre_sample`) is not run: its outcome is this error, written before any `pre_tool` hook. The offer
is read from the reply (*meta.offered*, D35 §1, proposed), so a batch loaded pending, or gone back
to, is checked as it would have been; a reply that records none (written before, or drafted by a
hook) is not checked. A call within a tool, a firing's or a job's, gets the same error for a tool
outside its *reach*.

### reach
`CallDraft.reach`, `ToolCaller.reach`, `ToolCaller.tools`; recorded as a hook group's `reach`, a
`job` node's `reach`, a reply's `meta.offered` · D35 §1, D36 §3, D37 §1-2 (proposed, pending John) · new

The tools a piece of code may call. A model's reply reaches what its sample was offered. Code
no sample made reaches what the cursor that made it was offered when it did, captured then and
kept in the tree: a hook group, what the `code` call that installed it could call; a job, what
the code that started it could call (a model's call: its sample's offer; a firing's or a job's
script: that script's reach). Installing in a firing joins the firing's group, so a reach is never
widened by the code that holds it; reinstalling a hook from a cursor that is offered more now
captures the wider offer. A call outside it answers `tool not offered: X`, and in a script a tool
outside it is no function (a `NameError` that says so). Only a narrowed offer (one a
`pre_sample` hook chose) is captured as a list of names: code made where nothing narrowed the
offer records none, and reaches every tool, so a tool registered later (an MCP server's that
connects after the install) is reached too. A record written before reach was kept holds none:
every tool, as before.

### off by default (a built-in)
`OFF_BY_DEFAULT` in `tau._builtins` · D24 M10, D19 · new (8E-4); `agents` left it in 0.18

A built-in that `load` must turn on: its row in `tau ext list` is `off` with `off (default); to turn
it on: tau ext enable KEY`. `load: {KEY: true}`, `tau ext enable KEY` and `-e KEY` turn it on;
`--no-extensions` does not. They are `bash_guard`, `code`, `hooks`, `jobs`, `mcp`, `recall`, `router`, `search` and
`token_calls`. **`FILE_ERRORS`** in `tau._builtins` is what a built-in raises for a user's or project's file it
cannot use (`SkillFileError`, `McpConfigError`): the start stops with the message alone, as an
`ExtensionLoadError`.

### rest (a handle's) and an abort of the waiter
`TreeHandle.rest` · D24 M7 · amended (8E-3)

When the cursor a handle works for (a hook's or a tool's own cursor) is aborted or sent elsewhere
while its `rest` is out, the wait ends at once and returns `Ending.Aborted()`. An abort never
cancels a hook, so this is how a hook learns to stop waiting; the cursor waited on is not touched.

### copy and derived marks (tree screen)
`tau.tui` tree screen · D23, D24 M1 · new (8E-3)

`≈` after a derived node's text, `≡ (copy of N)` after a copy. The detail pane says `copied from
node N` or `derived from node N` above `walk before: X nodes, about Y tokens` and `walk after:
...` (the walk to the source and the walk to this node), and `p` highlights the source node.

### Extension loading: source, key, drop-in, shadowed, load
module `tau._extensions` (private; the names below are exported from `tau`) · D19 · new

A **source** is one place extension code comes from; its **key** is the name `load` and `-e` use
for it, and it obeys the extension-name rule (letters, digits, `_`, `-`). There are five kinds, in
**load order** (which is no longer hook order: each point sorts by *hook order*, D28): a **built-in** (a class in `tau`, built at each load from the `LoadedConfig`: `agents`, `attachments`,
`bash_guard` (off by default), `base_tools`, `code` (off by default), `compaction`, `fetch`, `hooks` (off by default), `jobs` (off by default), `mcp` (off by default), `permissions`, `prune`, `recall` (off by default), `router` (off by default), `search` (off by default), `session`, `skills`, `step_limit`, `token_calls` (off by default), `tokens`, `undo` and `usage`, key its name); an installed package's registration in the `tau.extensions` group (key the registration's
name; it must name a module, not `module:attr`); a user **drop-in** (`$TAU_HOME/extensions/NAME.py`
or `NAME/`); a project drop-in (`.tau/extensions/NAME.py` or `NAME/`, imported from the bytes trust
approved); and `-e`. Within a row, sorted by key; names starting with `.` or `_` and anything that
is neither a `.py` file nor a package directory are ignored. Every source but a built-in is read by
one rule (C3's): a module with a `str` `name` is the extension, otherwise its `extensions` is a
non-empty list or tuple of extension objects, added in order; anything else is an
`ExtensionLoadError` naming the source and the rule. A file is imported under a private module name
derived from its resolved path; a package's module under its real name. **Shadowed**: for one key
the nearest row wins and the others are never imported (the project's `plan_mode.py` over the
user's; `-e ./search.py` over the `search` package); two sources of one key in the winning row are
an error naming both.

**`load`** is the top-level config key, an object from source key to `true` or `false`, merged like
every object (nearest layer wins, `null` drops). It lives in the files only (a `Config` node
cannot set it). A source is on unless `load` says off (or, for packages and drop-ins,
`--no-extensions`); `"KEY": true` where no source has the key stops the start, `false` there is
allowed and `tau config check` warns. The key `retry` (D24) is the provider wrapper's switch:
it is no extension, but it is listed by `tau ext list` and switched by `tau ext disable retry`.

`load_extensions(loaded, *, explicit=(), discover=True) -> list[Extension]` is the one entry point
every frontend calls after `load_config` and before opening a session: the built-ins `load`
leaves on and, with `discover`, the packages and drop-ins it leaves on (the project's only if
trusted), then `explicit` (`-e` values: a path if it has a `/` or ends in `.py`, else the key of
a source, discovered or built-in, which loads whatever `load` says; naming one is the consent and
needs no trust). `base_tools` is built when this runs, in the process's working directory, so a
program that calls it changes directory first, as `start_session` does. A program that changes directory makes the paths absolute first; `start_session` does. Each source is imported and given the driver's definition
checks (extension names, tools, commands, options types) so a failure names its source; then the
checks across sources (one extension name, one tool name) and the `load` keys. **Every** failure
is reported, as one **`ExtensionLoadError`** (an `ImportError`; `sources` the failed
`ExtensionSource`s, the first underlying exception `__cause__`) whose message is, per failure,
`extension "KEY" failed to load; tau did not start.`, the `source:`, the traceback lines in the
source's own files, the exception, and the one command that gets past it (`tau ext disable KEY`,
or "fix it or drop the flag" for `-e`). The program exits 1 before it opens or writes a session
(a failed discovered source stops the start: 0.15 only noticed). The driver adds `tau` first; a
program adds `session_name` (D18) after `load_extensions` returns (see *session_name*).

`list_extensions(cwd, environ, *, explicit=(), discover=True) -> list[ExtensionSource]` imports the
same and returns one **`ExtensionSource`** per source in load order, `tau` and `session_name` (both `always`) first: `key`, `state`
(a **`SourceState`**: `always`, `on`, `off`, `shadowed`, `failed`, `untrusted`: a project that is not trusted is never
asked, and imported not at all), `kind` (a **`SourceKind`**: `built-in`, `package`, `user`, `project`, `explicit`, or
`load` for a `load` key no source has), `origin`, `detail` (why not on; for a source that is on, its
extensions' *warnings*), and for a source that is on the `extensions`, qualified `commands` and
`tools` it provides, and **`summaries`**, each command's summary (the first sentence of its
description's first paragraph, on one line), in `commands`' order. It is not served over the wire. `tau ext enable KEY` prints that detail, so a
warning is heard when the source is turned on, not first at the next start.

### tau ext, -e, --no-extensions
`tau.cli` · D19 · new

`tau ext list [-e VALUE] [--no-extensions] [--json]` prints a row per `ExtensionSource` (key, state,
origin) then indented lines: the reason, or a line per command (bare where one source has it,
else `ext:name`) with its summary, then `tools: ...` (`commands: none; tools: ...` for a source
without commands); `--json` is one JSON object per source per line (the dataclass's
fields). Exit 1 if any source failed. `tau ext enable KEY` / `tau ext disable KEY` write
`load.KEY` into the user's file (`UserConfig.save_load`) and say so; a key no source has is a
`ConfigError` listing the keys and writes nothing; a project layer that sets the key the other way
is said to win, and its file is never written. **`-e VALUE`** (also `--extension`, repeatable) and
**`--no-extensions`** are `extension_flags()`, a parser a program passes as `parents=` and reads as
`start_session` reads them from the parsed args: `-e` names a file, a package directory or the key of a source (discovered or built-in) and loads it
even if `load` or `--no-extensions` turns it off; `--no-extensions` turns off packages and drop-ins
only (the built-ins follow `load`); `-e x.pyc` is refused.

### Session catalog: sessions directory, session id, info.json, SessionInfo, ref
module `tau._sessions` · D18 · new

The **sessions directory** is `$TAU_HOME/sessions`, or `--session-dir DIR` for one run (a flag only;
`sessions_directory(home, given)`); it is created with mode 700 when the first session is. A
session is one subdirectory named by its **session id**, `YYYYMMDD-HHMMSS-xxxxxx`: the UTC creation
time and six random hex digits (`new_session_id(now)`), so `ls` lists them in creation order and a
date works as a prefix. It is made by an exclusive `mkdir` (mode 700; a collision is `Exists`, with
no retry) and holds the store's `log`, `scratchpad` and `dropped-*` and **`info.json`**, the
catalog's alone: `{"cwd": ..., "name": ..., "forked_from": {"session": ..., "node": ...}}` (`cwd`
required). It is written whole (temporary file, fsync, rename, fsync the directory) before the log
exists; core and the store never read it, so a session is still a pure function of its log and
scratchpad (I7). A missing, unparsable or `cwd`-less one makes the session unopenable and its row an
error; there is no migration. Anything in the sessions directory that is not a directory is ignored.

A **session's working directory** is `info.json`'s `cwd`: the resolved directory it was created in,
never changed (a fork inherits its source's). The program changes into it at start (`os.chdir`, see
*shared start*); if it is gone, opening fails and names it (`FileNotFoundError`), while `tau
sessions` and `tau export` still work. **`--no-session`** keeps the session in memory
(`directory=None`): never listed.

**`SessionInfo`** is a listing row: `id`, `path`, `cwd`, `name`, `forked_from` (**`ForkedFrom`**:
`session`, `node`), `updated` (the log's mtime in seconds, which every synced write moves), `first`
(the text of the first `User` node, read from the start of the log only
as far as that node, for a row with no `name` and only when asked for) and `error` (a directory
that is not a readable session is a row with an `error`, never skipped). `title` is the name, else
`first` on one line (cut to 80 characters), else `(no messages)`. `list_sessions(sessions, *,
cwd=None)` scans the directory every time (no index, which would be a second source of truth),
newest `updated` first, keeping the rows whose `cwd` equals the resolved `cwd` exactly (error rows
always); `session_info(path)` is one row. Dropped from 0.15: message count and last message.

A **session name** is optional text in `info.json` (not unique; stored stripped, never empty
and with no `/` or `:`, which a ref reads as a path or as `:NODE`: `ConfigError` says so; only
`rename_session`, `tau sessions name REF ''` and `/name ''` remove one; no model sees it), set by `-n NAME`, `tau sessions name REF [NAME]`, `rename_session(path, name)` and
`/name [NAME]` (see *session_name*). A rename replaces `info.json` whole and takes no lease; the
last of two wins; no event announces it. Auto-naming is dropped.

A **ref** is `SESSION` or `SESSION:NODE`: `SESSION` is a path (it contains `/`), an
id, an exact name or a unique id prefix, tried in that order, over the whole sessions directory
(`find_session`); `:NODE` is read only when the ref ends in `:` and digits. A name or prefix of
several sessions, or of none, is **`UnknownSession`** (a `LookupError`), listing the candidates with
their `cwd` and age. `--session REF` takes no `:NODE` (the error says to use `--fork REF:N`).

**`tau sessions [--all] [--json]`** prints a row per session: id, age, (with `--all`) `cwd`, title
(`cut` and `awk` work); `--json` is one JSON object per line with the fields of `SessionInfo`.
`tau sessions name REF [NAME]` prints the name (exit 1 if it has none), or sets it. **`tau export
REF [-o FILE] [--thinking]`** writes the walk of the REF's node, else the first cursor's, as
Markdown (see *to_markdown*). Both take `--session-dir`.

Helpers in the module: `make_session_directory(sessions, now, cwd, name, forked_from)` (the exclusive
`mkdir` and the first `info.json`), `read_name(path)` and `age_of(row)`
(`now`, `5m`, `3h`, `2d`: the age `tau sessions` prints).

### first cursor, first_cursor_node
`tau._open`, `tau._sessions` · D18, D22 · new

Which cursor a frontend shows, or `-p` sends to: the open cursor with the lowest id; if none is
open, the closed cursor with the lowest id, which the client reopens (a new id with the old
labels). `open_client` makes the choice from the snapshot its client's stream opens with (a
`CursorView` per open cursor, a `CursorGone` per closed one), so it works on a local and a remote
client alike; D18 had `first_cursor(session, client)`, which needed the `Session` and is gone.
`first_cursor_node(session)` makes the same choice without writing: the open cursor's `at`, or the
closed one's last node; a fork and an export with no node given use it. The choice among other
cursors is the frontend's (D16, D17).

### open_client, Opened, attach
`tau._open` · D22 §8 · new

**`open_client(args, *, client, environ, cwd, system=None, prompts=None, pick_session=None, own=(),
model=None, clock=None)`** (async) opens the session the session flags choose and a client named
`client` of it, for a frontend. If the choice is an existing session and a live `tau serve` holds
it (its serve record answers `hello`, D21 §9), the client is a `RemoteClient` of that server: it
**attaches**. `-e`, `--no-extensions`, `--set`, `-n`, `own` and `--model` are then a `ConfigError` (the
server's session is loaded), and a session held by a process that is no
server is `Leased`. A new session, a fork and a session nobody serves are started here
(`start_session`) and the client is `driver.client(client)`. It reads the client's stream up to
the first `Labels`, picks the first cursor from it (reopening a closed one), and returns an
**`Opened`**: `client`, `cursor`, `snapshot` (the events read, so the caller loses none), `welcome`
(the server's; for a local start one built from it; `None` for `--no-session`), `started` (the
local `Started`; `None` when attached) and `close()` (close the client; a local start is also
stopped).

### shared start: start_session, Started, SessionFlags, session_flags
modules `tau._session_start`, `tau._sessions`, `tau.cli` · D18 §5 · new

The one start `tau`, `tau -p` and `tau serve` all call, so they agree. `session_flags()`
(`tau.cli`; `add_help=False`, for `parents=`, as `extension_flags()` is) parses `-c/--continue`,
`-r/--resume`, `--session REF`, `--fork REF`, `--no-session` (at most one of the five; `ConfigError`
otherwise), `-n/--name NAME`, `--session-dir DIR` and the prompt flags (see *system prompt*); **`SessionFlags.of(args, cwd)`** reads them,
making `--session-dir` and a path REF absolute against `cwd`, the directory they were typed in.
The start resolves them, writing nothing, to a new session, an existing one or a fork (with the
sessions directory, the working directory to change into, and the source and node): `-c` is the newest session whose `cwd` is this directory
(`UnknownSession` naming the directory and the sessions directory if none); `-r` asks `pick(here,
everywhere)`, a **`PickSession`** (Phase 8's picker; without one, `ConfigError`); `--session`
opens a REF. A leased session is an error, never a stand-in: `Leased`, naming the session and
suggesting `--fork ID`.

**`start_session(args, *, environ, cwd, system=None, prompts=None, pick_session=None, own=(),
model=None, clock=None)`** (async) does, in this order: (0) the above, with `-e` paths made
absolute; (1) `os.chdir` into the session's working directory (a new
session's is the resolved `cwd`), before anything reads the config or `cwd`, and for an existing
session take its lease, so `Leased` comes before a trust question or an extension's import; (2) `load_config`,
`load_extensions` (`-e`, `--no-extensions`), the `session_name` extension (added after the loaded
ones, for a session with a directory) and `select_model` (a new session only, and only when
`--model` or `default_model` names one, else it has none: D39; another records its model, or
none, in its `Config` nodes, so `--model` on
it is a `ConfigError` naming `/model`); (3) for a **new**
session only, `system(cwd, loaded)` (**`SystemText`**) is the text of its `System` node; by
default `tau.system_prompt` with the prompt flags (see *system prompt*), and a program with its own
prompt passes `system` (the prompt flags are then a `ConfigError`: they would be ignored); (4) create the session (`Session.create` in a new session directory
with its `info.json`), use the one leased in (1) (`-n` names it), or fork it (`Session.read` of the source, no
lease, written with one sync, `forked_from` recorded once; `-n` names it), build the providers and
start the `Driver`. A failure before step 4 creates nothing; a session this call created is removed
and the lease given back if a later step fails. It returns **`Started`**: `session`, `driver`, `providers`, `loaded`,
`model`, `cwd`, `directory`, `created`, `sources` (the extension sources the start planned, one
`ExtensionSource` per row of `tau ext list`), `prompt` (the parts of the system prompt it
assembled, for a new session whose text the start made; else `None`) and `never_used`. `sources`
and `prompt` exist for the **start report** (D22 §7; below). `--set EXTENSION.FIELD=VALUE`
(`tau.cli.option_flags()`, read as `args.set_options`) is applied between (2)'s loads: the values
are read by the loaded extensions' options and the config is loaded again with them as the `cli`
layer, which is checked (a bad one is a `ConfigError` before a session exists). `Started.stop()` stops the driver, deletes
a **never-used session** (created by this run, still only its created nodes and no pending item)
while the lease is held, then closes the session and the providers; a session named during the
run (`/name`) counts as used; a crash can leave one, listed
as `(no messages)` and removed with `rm -r`.

**`Started.serve(socket=None, *, idle=None)`** (async, D21) serves the started session as `tau serve`
does, for a program that embeds τ: it binds `<home>/serve/<id>.sock` (or `socket`), writes the **serve
record** naming this process, and returns the `Server`, so `tau -c` in the session's directory
attaches to it. `Server.close()` is the whole teardown (socket, driver, `Started.stop`, then the
record, in that order; a second call is harmless); a session in memory is a `ConfigError`.

### print mode, tau -p, rest, exit status 3
modules `tau._launch`, `tau._print_mode`, `tau.cli` · D22 · new

**`tau -p [flags] [MESSAGE...]`** is the one-shot client: one `Client`, one cursor, nobody to ask.
The message is the words joined with spaces, then (stdin not a terminal and either speaking within
3 s or asked for with `-` as the first word) a blank line and stdin;
a message that starts with `/` is a command line (`parse_line`; an unknown command is sent as
text). It opens the session as a frontend does (**open_client**), sends, and waits for **rest**:
the first `CursorView` of the cursor, read after the call returned, that is not busy. stdout is the
text of the last `Assistant` node it added when that node makes no calls (`--json`: instead a
`Welcome` line and every event the client hears, one object per line, as the wire sends them);
stderr gets `tau: ` lines (notices, a hook's failure, questions answered or declined, why it
stopped, the failure; with `--verbose` the **start report** and a line per node, step ending and
question). The exit status: 0 the model finished, 1 a failure, 2 usage, **3 stopped before
finishing** (the cursor rested with auto-step off, ended `Halted` or `Aborted`, or the message is
still pending; always with a stderr line saying why), 130 interrupted (the first SIGINT aborts
the cursor and waits for it to rest; the second leaves at once). `-m/--model`, `--json`, `--answer`,
`--set`, `--verbose` and `-v/--version` (`tau VERSION (protocol N)`) are its flags; the first
argument decides the parser, so `tau -p sessions` sends the word "sessions".

### answer rule, --answer, --decline
`tau._launch.AnswerRule` · D22 §5 · new (amended 2026-11-12: `--decline`, no implicit decline)

**`--answer EXTENSION[:TEXT]=VALUE`** (repeatable) tells `tau -p` how to answer a question. The
value is after the last `=`, the extension (the asker's name, or `*`) before the first `:` of the
rest, and `TEXT` is a glob over the question's text (default `*`). **`--decline EXTENSION[:TEXT]`**
is the same rule with no value: it declines (`answer(id, None)`). Both flags make one list in the
order typed, and the first rule that matches wins; an answer's `VALUE` is read by the question's
schema as a typed answer is (`commandline.value`). A rule whose value the schema refuses aborts
the run's cursor and exits 1, naming the rule and the question. **No rule matches: the question
is never declined for it.** `-p` shows it (`question N from EXT on cursor C has no rule: "..."`)
and stops, exit 3. Attached to a server, the question stays open for the server's other clients
or the next `tau -p --answer`; local, nobody else can answer it, so the run's cursor is aborted.
Attached, `-p` rules on the questions of the cursor it attached to, those already open included
(answering them before it sends), and of the cursors its run opens; the others are the server's
other clients' and it never rules on them. A rule naming an extension that is not loaded is a
usage error (exit 2).

### TUI, tau.tui, TauApp
modules `tau.tui` (public), `tau.tui._app`, `_run`, `_line`, `_forms`, `_fields`, `_chat`,
`_transcript`, `_editor`, `_status`, `_themes`, `_dialogs`, `_moves`, `_tree`, `_picker`,
`_switch`, `_choose`, `_palette`, `_windowed`, `_window`, `_screens` · D23 · new (8C-1, 8C-2, 8C-3)

The Textual frontend. **`tau`** with no `-p` opens it; **`TauApp(client, cursor, *, welcome, home,
cwd, snapshot=(), theme=None, reconnect=None, sessions=None)`** is the app, a frontend of one
`Client` that views one cursor at a time (the **viewed cursor**; `sessions` is the sessions
directory Ctrl+O lists). It touches only its `Client`. One listener, a worker running
`async for event in client`, feeds a **SessionView**; the widgets draw from it. **The launch**
(`tau.tui._run`): `open_client` first, with prompts on the plain terminal (a trust question is asked
before the screen opens, and `--verbose`'s start report goes to stderr before it), then
`await app.run_async()` on the same loop as the driver, then `Opened.close`. A session a live
`tau serve` holds opens as a `RemoteClient` and the app is the same code; `reconnect` (given for
an attached session) makes a new client with the same id when the stream ends in `ConnectionError`,
and the fresh snapshot rebuilds the screen (`Opened.reconnect` dials the address in the server's
record, so a server started with `--socket` is found, and replaces `Opened.client`); without it the failure is shown, the transcript stays
readable and the exit status is 1 once the person quits. `tau.tui` is the fourth public module;
`textual` is a dependency imported only when the screen opens. The keys: Enter sends, Ctrl+J starts
a line, Tab completes, Esc aborts the step (or declines the question the keyboard is in), Ctrl+C
aborts if busy, else clears the draft, else quits when pressed twice, Ctrl+R folds thinking, Ctrl+T
tool boxes, Ctrl+Q quits, and (8C-2) Alt+Left and Alt+Right view the previous or next cursor,
Ctrl+Z edits the last message, Ctrl+G the tree, Ctrl+O the session picker, Ctrl+N a new session,
Up on an empty editor takes back a pending line, and (8C-3) Ctrl+P the command palette and Ctrl+Up and Ctrl+Down a page of the transcript (at its edge, the render window slides). `screen_text()` is the screen as plain text (tests read it); `toasts` is
every toast shown, notices included, and `notified` the same toasts whole (Textual `Notification`s: title, severity, timeout; a notice is toasted under its extension with its level's severity, D32 §2).

### SessionView
`tau.tui.SessionView` (with `LiveLayer`, `FormingCall`, `LiveOutOfOrder`; `tau.tui._view`) · D23 §2 · new

A frontend's picture of the session, built from its stream with `hear(event)`: each open cursor's
`CursorView`, the closed cursors (`CursorGone`), the `Labels`, the nodes by id (from `Appended`),
the notices, and the **live layer** of each cursor whose `Live` the client hears. The layer follows
model.md §9's client rules: a reply's text, thinking and forming calls are drawn over the cursor and
dropped when its view has another `at` or is not busy; a `CallArgs` whose `CallNamed` was never
heard is a broken stream: `hear` raises `LiveOutOfOrder` (the TUI says so in an error toast) and
the layer holds none of that reply until it is over; a call's tool progress, keyed by `(node, call_id)`, is dropped when the `Results`
node answering it arrives. `path(tip, at)` is the nodes after the tip down to `at` when `at`
descends from it through nodes the view holds, else `None`. No Textual and no calls: tested with
events alone.

### viewed cursor
`TauApp.cursor` · D23 §2 · new

The cursor whose walk the transcript shows and whose `Live` the app watches. A `CursorView` whose
`at` extends the walk appends the new nodes; one that moves elsewhere (a go-to, another client's
branch) reads `walk(at)` again. The app starts on the first cursor (`Opened.cursor`) and
`TauApp.view(cursor)` switches: it `watch`es the new cursor (so its sample in flight is caught up),
forgets the old one's live layer, reads the new walk and shows its questions, pending lines and
status. Closing the viewed cursor moves the view to the lowest open one.

### attached-only screen
`tau.tui._screens.TauScreen` · D23 · new

The app's default screen (`TauDialog`, every dialog's base, shares its two overrides): a screen that does
not find a widget which has left the DOM. Textual finds the widget under the pointer from the last
paint's map, and the transcript removes widgets between paints (a streaming reply's last block, a
committed reply's live box, a sliding window's blocks). On a mouse down Textual reads the removed
widget's parent, which is `None`, and crashes. Here a widget that is no longer attached is not under
the pointer: `get_widget_at` raises `NoWidget` and `get_widget_and_offset_at` answers
`(None, None)`, which is what Textual answers for a point with nothing at it. `TauApp` names it as
its `_default` mode's screen.

### keys typed ahead, KeysAhead, TauDialog.Ready
`tau.tui._ahead.KeysAhead`, `tau.tui._ahead.Typed` (private), `tau.tui.TauDialog.Ready`, `TauDialog.ready` · D23 §2 · new (0.18)

The keys and bracketed pastes (`Typed`) a person types after asking for something that opens
dialogs, while none of them has the keyboard. A **request** (a move, Enter on a `/` line) is a
task that calls the session before its first dialog and may call it again between dialogs
(`/config` alone: the picker, then the options, then their form; a command missing arguments: a
picker per closed argument, then the form), and a dialog once pushed takes the keyboard a message
after it is mounted; a key typed in any of those gaps went to the editor or to a screen with
nothing focused. Each request has a **hold** for as long as it runs: from the move key (the moves
are priority bindings, so the app sees them before the next key, and only over the transcript's
screen), or from Enter on a `/` line (the editor hands over the keys and pastes already queued to
it), until the request ends or knows it opens no more dialogs. `TauApp` holds what is typed while
a hold is on and the transcript's screen is on top, or while the top screen is a `TauDialog` that
is not yet `ready`; also anything typed after something held, so nothing overtakes it. While a
ready dialog is on top (the request's or any other) or another screen is (the command palette),
typing goes to it as it comes. A dialog posts `TauDialog.Ready` (an event, which
`TauApp.on_event` takes) to the app after its `on_mount` has asked for the keyboard; what is held
then goes, in the order typed (`Message.time`), to its field. A `Ready` never ends a hold, so a
dialog that is not a request's own cannot release that request's typing. When the last hold ends
(none was needed, it was refused, it failed, it was cancelled, its last dialog closed), what is
held goes to wherever the keyboard is then, the editor, after any line given back to it: where it
would have landed had the person waited. Escape is held like any key, so one typed ahead closes
the dialog once it is up. Ctrl+C and Ctrl+Q are never held.

### terminal gone (the TUI's hangup without SIGHUP)
`tau.tui._run._watch_hangup`, `_Ended.lost`, `_Ended.hung_up`, `_Ended.gone` (private) · D23 §2 Signals · new (0.18)

The kernel sends SIGHUP to the leader of the terminal's session: τ only when nothing started it.
Under a shell the shell has it and passes it on later, while τ's terminal already answers EIO.
An `OSError` that ends the app is the hangup when τ has had SIGHUP, or when the terminal is
**gone**. On Linux, `os.tcgetpgrp` on it fails with EIO, which Linux answers on a hung-up
terminal (and ENOTTY on what was never one). macOS does not revoke a terminal whose other end
closed but marks it a zombie, which still answers `tcgetpgrp`; there kqueue's read filter
reports EV_EOF for it. Nothing in Textual ends the app on a terminal that is gone (its
input thread reads end of file over and over, its output thread dies of EIO, and the app then
blocks on its full output queue), so `_watch_hangup` keeps a thread waiting on the terminal
while the launch runs (Linux: `poll` for POLLHUP, proved with `os.tcgetpgrp`; macOS, whose
`poll` asks a descriptor nothing when given no event: kqueue, edge-triggered so input wakes it
once, for EV_EOF), and on a hangup it ends the launch as SIGHUP would (`lost`). A system that
will not watch the terminal fails the launch with the reason. Either way the launch ends as on SIGHUP (129), and the shell's
SIGHUP, when it comes, is that same hangup (`gone`), not a second signal that would cancel the
close.

### transcript
`tau.tui._transcript.ChatDisplay` · D23 §2 · new

The scrolling list of boxes for the viewed cursor's walk, following the tail. A `User` node is a
box titled with its author when that is not this client (`[me:other]`, `[gamemaster]`); an
`Assistant` node a box with its thinking in a folding region and a tool box per call, whose
outcome is folded in from the `Results` node by call id (a check, a cross, or a stop sign), and
its usage (`meta`) under it; a `System` node one folded line, a `Config` node one dim line; a
`Custom` node a dim line, and the `sample_error` core writes beside the walk an error box under
the node the cursor is at (it is on no walk, so a later `walk` read does not draw it). The
live layer is one dashed box until the node arrives. It draws a **render window** of the walk (see *render window*), not the whole of it.

### render window
`tau.tui._window`, `_windowed.WindowedWalk` · D23 §7 · new (8C-3)

The part of a long walk the transcript draws: the last four turns (a turn starts at a `User` node), or fewer when they hold more than a hundred nodes, and never a turn cut in half; a row above says how many nodes are not drawn, and a row below, while the window is slid back, how many are after it. Scrolling against the top or bottom edge (the wheel, or Ctrl+Up and Ctrl+Down) slides it one turn; a node that falls out of the window at the head is removed while the reader is at the tail (held until they return if not); a message this client sends brings the window to the tail. Presentation only: the walk, `tip` and the session do not change. Carried in idea from 0.15's `render_cap_start` and `window_end`, written over nodes.

### pick dialog
`tau.tui._choose.PickDialog` · D23 §3, §10 · new (8C-3)

Choose one value from a list too long for buttons: a filter field over a list (matches hold every word, those that start with the text first), Up and Down move, Enter picks, Esc cancels; the current value is marked. It is `/model`'s picker (the values are `complete(cursor, "model", "")`, and any missing argument whose named type is a closed set, `model` or `cursor`), the extension picker of a bare `/config`, and the theme picker.

### options form
`tau.tui._forms.OptionsDialog` · D23 §3 · new (8C-3)

The form renderer over an extension's options (`Client.options`), each field showing its value now, with a *save for every session* switch. It returns only the options that changed; the app sends them as `configure(cursor, extension, changed, save=switch)`: a `Config` node on this branch, and with the switch also the user's config file (`UserConfig`, never a project's). Nothing changed is a toast, and a value the extension refuses is a toast with nothing written.

### command palette
`tau.tui._palette.TauCommands` · D23 §2 · new (8C-3)

Ctrl+P, Textual's palette with τ's commands in place of its own: Theme, Tree, Sessions, New session and Quit. Each is a move (`TauApp.action_move`), so the palette and the keys do the same thing.

### command line (the editor's)
`tau.tui._line.CommandLine` · D23 §4 · new

The part of the app that knows the session's commands (`Client.commands`, and the options forms
`/config` takes) and does three things with the editor's text: lists the commands whose name starts
with the first word typed (the popup's rows, the qualified name where two extensions share one),
completes the last word (Tab: `complete_line` for a `/` line, `complete(cursor, "path", ...)` for
an `@` word of a message, `commandline.values` for a form's field or a question's answer), and
acts on Enter. A line is taken out of the editor when Enter is pressed and given back
(`TauApp.restore_draft`) if it was not used: refused, the session could not take it, or its form
was cancelled. Each line is its own task, so a command that waits for an answer does not hold up
the next line.

### editor, command popup, pending lines
`tau.tui._editor.ChatInput`, `CommandPopup`, `PendingInput` · D23 §2 · new

The **editor** is the message box: Enter sends, Ctrl+J starts a line, Up/Down at the first or last
line walk the lines sent, Tab completes through the app's `CommandLine` and further Tabs cycle the
candidates (a session that cannot complete is a toast, not a crash). The **command popup** under it
shows the commands while the first word is typed, the candidates of a Tab, and a warning that a
`/word` is no command and goes to the model as text. **Pending lines** are the cursor's scratchpad
items (`CursorView.items`) above the editor, an input under its author's name when someone else
wrote it.

### cursor bar
`tau.tui._status.CursorBar` · D23 §2 · new (8C-2)

One line of tabs, one per open cursor in id order: its id and labels, `…` while a step runs, `?`
while a question is open; the viewed cursor is in brackets (`[0 main] 1 scout …?`). Hidden on a
session with one cursor and no label. Alt+Left and Alt+Right move the view (around the ends). It
replaces 0.15's session sidebar and stream strip.

### edit last message
`tau.tui._moves.Moves` · D23 §2 · new (8C-2)

Ctrl+Z on an empty editor (with text typed it is the editor's undo; it is the editor's key, so it does nothing behind a dialog): `go_to` the node before the last `User` node of the viewed cursor's walk, and put that
message's text in the editor (0.15's rollback, as a branch: the old turn stays in the tree). On a
busy cursor it asks first, because a go-to aborts the step. With `undo:undo` among the commands and
the cursor at rest it runs the harness's `/undo` instead (D33 §5: `format=json`, `at` the viewed
node; `run_undo`, which a typed `/undo` runs too), which also goes back over `/compact`, `/prune` and `/clear`. **Reclaim** is its small sibling: Up on
an empty editor, with a line of this client's still pending, `remove_item`s it and puts it in the
editor.

### tree screen
`tau.tui._tree.TreeScreen`, `TreeIntent`, `ZoneTree` · D23 §6 · new (8C-2), reworked (TUI follow-up 1)

Ctrl+G. A full-size modal: the tree on the left, the highlighted node whole on the right with the
walk length of the viewed cursor in nodes and approximate tokens (characters ÷ 4, D24's estimate).
It draws a **spine** and **stubs** (below) from a `TreePlan`; a row shows the type tag and text,
and the cursors at it: an open one `◂ 1 scout` (the viewed one `◂ [0] main`; `…` while it works, `?`
while a question is open), a closed one dimmed `○ 2 compaction:1` (from `CursorGone` and the labels
that stay as restart records). A turn is one row (`user: text  +14 · 6 calls`) and folds; the rows
of a folded turn or stub have no widgets until it is unfolded. The path to the highlighted node is
tinted.
**Following**: while the screen is open the highlight tracks the viewed cursor as it moves (the
screen reads the app's `SessionView`, which the stream keeps current; it redraws at most every
100 ms). Moving the highlight by hand pauses following; `f` resumes it; the title says which.
A redraw (or `[` `]` `p`) places the highlight once the rows are laid out, a refresh later
(`ZoneTree.place_soon`); a key that comes first makes that placing before it acts
(`ZoneTree.settle`), so it moves from where the highlight was meant to be.
Keys: ↑ ↓ PgUp PgDn Home End move; ← → fold and unfold; Enter **goes to** the node; `v` **views**
the cursor at the highlight and redraws with its walk as the spine; `o` **opens a cursor** there;
`l` **labels** the viewed cursor; `[` `]` jump to the previous and next cursor mark; Esc leaves.
The screen returns a `TreeIntent` (action, the viewed cursor, node, text) and the app makes the
call (a go-to on a busy cursor asks first).
Carried from 0.15's `tree_browser.py`: `ZoneTree`, the layout, the fold keys and the detail pane.
Not carried: marks, branch-from-marks, copy and paste of subtrees.

### tree plan
`tau.tui._treeplan.TreePlan`, `TreeRow`, `TreeShape` (private) · D23 §6 · new (TUI follow-up 1)

The rows of the tree screen as data, made a level at a time. The **spine** is the viewed cursor's
walk, drawn straight down from the root, one row per node before the first turn and then one folded
row per turn (a `User` node and what follows it on the line). Where a node has more than one child
the line goes on through one, and every other child is a **stub**: one folded row for the whole
branch ("3 nodes, 1 turn") with the open and closed cursors on it. A branch at the last node of a
turn hangs level with the turn; one in the middle hangs inside it. A stub unfolds to its own line,
drawn the same way: it goes on through the child toward the lowest-numbered open cursor below it,
else the child with the longest line below it (the lowest id on a tie); the rest are stubs.
A folded turn's row lists the open and closed cursors inside it (at its later nodes or in a branch
hung in it), as a stub does. `children(row)` makes a turn's or stub's rows, `locate(node)` the
rows down to a node, `marks()` the nodes with a cursor at them. `TreeShape` keeps what nodes say
that never changes (and the turn rows nothing marks) between plans, so a redraw after a node
arrives costs a walk of the spine, not a rebuild of its rows; nothing is built for what stays
folded.

### SessionPicker, Switch, re-exec
`tau.tui.SessionPicker`, `tau.tui.Switch`, `tau.tui._switch`, `tau.tui._run` · D23 §5 · new (8C-2)

**`SessionPicker(rows, here, *, held=None, scope="here")`** is the dialog over `tau.list_sessions`
rows, newest first: title (`SessionInfo.title`), age, state (a **`Holder`**: `current` for this session, picking it closes the picker and does
nothing; `served` when a live `tau serve` holds it; `in use` when another process holds its lease
(an `flock` on its log, `is_leased`); `no reply` for a serve record whose server does not answer
`hello`, with the reason; `error` for a row that cannot be read. The last three are dimmed and not
pickable; `session_holders` finds them, and a failing probe never keeps the listing from opening) and, in the "all" scope,
`cwd`. Tab toggles this directory and all, `/` filters (every term, any order), Enter picks, Esc
cancels. `tau -r` shows it as a small app of its own before the start and then runs
`--session ID`; Ctrl+O shows it in the app. **`Switch(session, served=False)`** is where the person
asked to go (`None`: a new session): Ctrl+O and Ctrl+N leave the screen with `TauApp.switch` set.
**Re-exec**: `tau` closes the session as `Opened.close` does (one never used is removed), changes
to the directory it was typed in and replaces its own process with `tau` started for the switch
(`switch_argv`): the sessions directory and theme, the extension flags (`-e`, `--no-extensions`,
`--set`) unless a server holds the target (it would refuse them), and for a new session the model,
prompt flags and `--no-session`. One process holds one session and one working directory.

### header, status bar
`tau.tui._status.Header`, `StatusBar` · D23 §2 · new

The **header** is one line: the session's title (its first message), id and working directory
(`cwd` given to the app when the session is in memory). The **status bar** is the viewed cursor's
state: its model, working or idle, auto-step, how the last step ended, a cursor hook that failed in
it, and a line per extension that shows something (`Cursor.show`).

### question box
`tau.tui._forms.QuestionBox`, `QuestionStack` · D23 §3 · new

An open question, inline: docked above the editor, titled with the asking extension, with the text,
the field and the buttons. A question that only asks to choose among values has a button per value,
any other has its field and an Answer button; Decline (Esc in the box) answers `None`. A refused
answer (`ValueError`) stays in the box with the reason; `LookupError` (someone answered first)
closes it quietly; a question `to` another client shows its name and no buttons. A question whose
text holds an address (`http://` or `https://`, a sign-in's) has a Copy address button: the first
address, whole, to the clipboard by OSC 52. Several stack, oldest first. It never blocks the
screen.

### form renderer
`tau.tui._fields`, `_forms.FormDialog` · D23 §3 · new

One widget set from a JSON Schema, for a question's answer and a command's arguments: an `enum` is
a list of choices, a boolean a switch, a list of an `enum` a multi-select, anything else a text
field read by `commandline.value` and completed with Tab by `commandline.values`; `T | None` may be
left empty. It branches on the schema's shape and never on a command's or extension's name. A
command line missing arguments (`Parsed.missing`) opens it as a dialog, the typed arguments filled
in and the missing ones first; a value that does not read stays in the dialog with its problem.

### theme, tau.tcss, tui config key
`tau.tui._themes`, `tau.tui/tau.tcss`, `ModelCatalog.tui` · D23 §7, ruling 3 · new

A **theme** is a Textual `Theme` plus τ's palette of `$tau-*` variables; `tau.tcss` is structure
only, with no colour literal (a test holds it to that). The built-ins are `mocha` (default),
`latte`, `gruvbox`, `ansi` and Textual's own, adapted; a user theme is `$TAU_HOME/themes/NAME.json`
(`extends`, `palette`, `textual`), one that fails is a toast and the rest load. `--theme NAME` is for
one run (a usage error under `-p`); the **`tui` config key** is a top-level object in the config
files whose only key is `theme`, read from the user's file (`{"tui": {"theme": "latte"}}`); an
unknown name is a `ThemeError` (a `ConfigError`) before the screen opens. Picking a theme in the
app (Ctrl+P, Theme) wears it and writes `tui.theme` through `UserConfig.save_theme`; a file that
cannot be written leaves the theme as it was.

### start report
`tau._session_start.start_report` · D22 §7 · new

What `--verbose` prints, on stderr, before the first message, for `tau -p` and `tau serve`: the
session (id and directory, or in memory; new, opened or forked), the working directory, the model,
the config files read, each extension loaded with its source key and origin, and for a new session
the parts of the system prompt with their sizes. Built from `Started` (`sources`, `prompt`); an
attached `tau -p` reports the server's `Welcome` and the cursor's model. It is a report of what
happened, not a debug log (`tau.trace` is the profiler).

### system prompt, base text, context file, system_prompt
modules `tau._context`, `tau._config_layers`, `tau._sessions`, `tau.cli` · D20 · new

The **system prompt** is the text of the `System` node `Session.create` writes, assembled once by
**`system_prompt(cwd, loaded, *, append=(), context_files=True)`** and never rebuilt: editing an
`AGENTS.md` changes no running or continued session (I1). The shared start calls it for a new
session only; a program with its own prompt passes `system=` to `start_session`, and a frontend
that wants another passes another string. The parts, joined by blank lines, a part with no text
left out: (1) the **base text**, the nearest layer's `system_prompt` (`--system-prompt` is the CLI
layer, then the project's `.tau/config.json`, then the user's file), literal and with no
`{{fields}}`; with none set, the built-in `prompts/base.md` (package data; 0.15's prose without its
model sentence and tools list) with `{{cwd}}` replaced by the working directory; `"system_prompt":
""` is no base text, `null` drops an inherited value; (2) each `--append-system-prompt TEXT`, in
order; (3) unless `-nc`/`--no-context-files` or the config key **`context_files`** is false (a bool, default true,
nearest layer wins, `null` drops an inherited value, a non-bool a `ConfigError`; held as
`ModelCatalog.context_files`; for a program with no command line), the **context files** in a `<project_context>` block,
each as `<project_instructions path="/abs/path">`: one from `$TAU_HOME`, one from each directory
from `/` down to the working directory (the nearest last), then the trusted project's
`.tau/SYSTEM.md`.

A **context file** is the first of `AGENTS.md`, `CLAUDE.md` in a directory that is a regular file
(symlinks followed, named by the resolved path; a directory or FIFO of that name is skipped). A file
reached twice is read once, at its first slot. A linked worktree nested inside its main repository
(git's `.claude/worktrees/`) hides the main repository's file of the same name as its own. The
project's `SYSTEM.md` is the bytes trust approved (`Trusted.system_md`), never the file now, and is
read from the project's `.tau/`, not only the working directory's. `AGENTS.md` and `CLAUDE.md` need
no trust. No size limit. **`ContextFileError`** (a `ConfigError`) is a file that was found and
cannot be used (unreadable, not strict UTF-8, a symlink to nothing, or git's own files for the
worktree rule); it names the path and the cause and says `--no-context-files` and `"context_files": false`, and no session is
created. A leading BOM is dropped.

**`SystemPrompt`** has `text` and `sources`: a tuple of **`PromptSource`** (`origin`: `"base"`,
`"config"`, `"flag"` or a file's absolute path; `size`: the bytes of text it contributes), one per
part in order.

The **prompt flags** are in `session_flags()`: `--system-prompt TEXT`, `--append-system-prompt
TEXT` (repeatable) and `-nc`. On `-c`, `-r`, `--session` and `--fork` the first two are a
`ConfigError` ("the session already has its system prompt (node 1); start a new session for a
different one"; for a fork, "a fork copies its source's system prompt"), and `-nc` is accepted.
`system_prompt` is a config key of the files and the command line only: a `Config` node holding it
is refused like any key but `model` and `extensions`. A program's own `system` text refuses `-nc` (and the other flags) but not the key, which is config and not a flag the person just typed. **`tau context [-nc] [--system-prompt T]
[--append-system-prompt T]... [--show]`** runs the assembly in the working directory without a
session: a line per part (`SIZE  ORIGIN`), or with `--show` the text; `tau config check --show`
adds a `system_prompt` line naming the layer and a `context_files` line (`on` or `off`, and the layer that set it or `default`).

### session_name, /name
`tau._builtin.SessionName` · D18 · new

The built-in extension the shared start adds after `load_extensions`, for a session that has a
directory, built with that directory. Its one command, `/name [NAME]`, shows the session's name or
sets it (an empty name removes it); the result is `named 'X'`, `name removed` or `(no name)`. It is
not a D19 source: it has no key, `load` does not govern it, `--no-extensions` does not remove it,
a loaded extension named `session_name` is a name clash, and `tau ext list` shows it as `always`.
Over the wire `/name` is an ordinary command.

### to_markdown
`tau._markdown` · D18 §8 · new

`to_markdown(nodes, *, thinking=False, of=None) -> str` is pure over a walk's nodes and deterministic (no
export time or node times). `System` is under `## System` inside `<details>`, in a fence; `User`
is `## User` (`## User (by gamemaster)` when an extension wrote it); `Assistant` has its text parts
as written, each call as a line (`**Call:** tool (id)`) and a fenced block of its `args_raw`, and a
stop other than `End` or `Tools` as an italic line; `Results` is one fenced block per outcome headed
`**tool** ok|error|interrupted` (with `(by extension)` when an extension answered it; `LookupError`
for a call no earlier `Assistant` node made); `Config` is one italic line; `Custom` nodes are left
out (they never reach a model). Thinking is a blockquote and only with `thinking=True`. Each
fence is one backtick longer than the longest run of backticks in its content (three at least).
With `of` (a `SessionInfo`) it starts with the header `tau export` writes: the title, the id,
`cwd`, the node (the walk's last) and `forked_from`. The tree is not exported (Markdown is linear:
export each branch by `REF:NODE`).

### read copy, Session.read
`Session.read(directory)`, `Store::read` · D18 §7 · new

An in-memory copy of a stored session as of its last sync, taking no lease, cutting nothing and
writing nothing (no `dropped-*`). The store reads the scratchpad first and then the log; D12's order
(the log is synced before the scratchpad is replaced) means the log read is at least as new as the
pad, and replay drops what the newer log delivered, as load does. A record being appended ends the
scan, as a torn tail does on open. Like any in-memory session it accepts changes and never saves
them. Fork and export use it on a session another process holds.

### approved files (`tau._project_code`)
module `tau._project_code` (private) · D19 · new

`ApprovedFiles` is the import finder of one project source: it serves the module's source from the
bytes `Trusted.extension_files` holds (compiled under the file's real path, so a traceback names it)
and refuses a module not among them, even if a file by that name has appeared. A module changed
after approval cannot slip in; relative imports work; nothing writes `__pycache__` into the
project. Only imported modules come from the approved bytes: a data file an extension reads at run
time (`__file__`, `importlib.resources`) comes from the disk as it is then.

## Hooks

### hook
retires the 0.15 hooks, handler policy, chain

A Python function an extension registers at one hook point. `None` carries
on; a string stops. Hooks at a point run in **hook order** (see *hook order*).

### hook order, order, guard, observer
`order` (an extension attribute), the config key `extensions.NAME.order`, `ModelCatalog.orders`
(module `tau._hook_order`) · D28 · new

Every hook (one extension at one point) has an **order**, an integer, default 0; at each point the
hooks run sorted by `(order, load position)`, so with none set they run in load order. The
extension declares its default in its `order` attribute: an `int` (every hook it has) or a
mapping from hook point to `int` (`DefinitionError` at load for anything else, a hook it does not
have, or an `int` on an extension with no hooks). The config's `extensions.NAME.order`, same
shape, overrides it hook by hook; it is not an option (every extension has it, and
`ModelCatalog.orders` holds it apart from `extensions`), it is read from the config layers only
(`--set NAME.order[.HOOK]=N` for one run; a `Config` node cannot set it), and a bad value for a
loaded extension stops the start and is an error in `tau config check`. Conventional values:
**guard** −100 (a hook that halts: a budget, a permission), **edit** 0, **observer** +100
(a hook that records or shows). `tau ext list --hooks` prints each point's run order.

### hook point
*spike* `Hook` (the seven cursor points, exported from `tau` as `Hook`) · new

`pre_step`, `pre_input`, `pre_sample`, `pre_reply`, `post_reply`,
`post_result`, `post_step` (cursor hooks, each a `Job::Hooks`), and
`pre_tool`, `pre_result` (tool hooks, run by the driver inside `RunCalls`). Python
names them as strings: `tau.CURSOR_POINTS` and `tau.TOOL_POINTS`. An
extension attribute named `pre_*` or `post_*` that is not one of these is refused when the
driver is built (see **check_extensions**), so a misspelt hook cannot sit silent. The
rule is on the name, not the kind: a dataclass field `pre_prompt` is refused too. Name such a
field for what it holds (`prompt_prefix`), not with those prefixes.

### cursor hook, CursorHook
`async def hook(cursor, subject) -> str | None`; `tau.CursorHook` is its `Protocol` · new

A string halts the later hooks of the point. An exception, or a return that is not a `str`
or `None`, or a `subject.draft` left as something that is not a `Draft`, fails the step:
`HookFailed("Type: msg")`, the traceback on stderr (never the log). The driver lives.

May move its cursor, write under `at`, set auto-step. Core allows these only
while a cursor hook job is out for that cursor (`in_hook`):
`Machine::hook_move`, `hook_write`, `hook_set_auto` raise `NotInHook` otherwise.
A handle kept from an earlier job is retired (see **retired handle**). They apply at once and sync
nothing; the phase's sync covers them. `set_auto(True)` in a step that is then
aborted leaves the cursor at rest: it wakes nothing.
Core checks no more than the tree's own rules (no hook edit limits).

### tool hook, ToolHook
`async def hook(node, call) -> str | None`; `tau.ToolHook` is its `Protocol` · new

Runs per call, in parallel. A string makes that call `Err(reason)` and halts the later
hooks of the point. Every `pre_tool` hook runs, even after one has set an outcome (the later
hook sees it and may change it). An exception, a non-`str` return, a `call.outcome` that is
not an `Outcome`, or a non-`str` `call.args_raw` makes the call `Err("Type: msg")`, blamed
on that extension, the traceback on stderr (never the log); the driver lives.

### start, stop (an extension's), lifecycle handle, START_TIMEOUT, STOP_TIMEOUT, extensions.NAME.start_timeout
`async start(tree)`, `async stop()` on an extension; `tau.START_TIMEOUT`, `tau.STOP_TIMEOUT` (`_lifecycle.py`); `ModelCatalog.timeouts` · D32 §4 · new

An extension's optional lifecycle, each a coroutine function (else `DefinitionError`). `start`
runs once, in load order, before the driver takes its first job (`Driver.start()` is async), and
is handed the **lifecycle handle**: a tree handle bound to the extension that stays live until its
`stop` returns, used from the extension's own tasks. Inside `start` its `rest` and `close_cursor`
are a `ValueError` (the driver takes no job until every start has returned). A `start` that
raises or outlives its timeout stops the ones started before it (reverse order) and fails the
start with `ExtensionLoadError` naming it (`extension 'mcp' did not start: …`), with its source's
row as D19 has it. `stop` runs at `Driver.stop` (and when a reload removes the extension), in
reverse load order, after its spawned tasks are cancelled; a failure is written to stderr (and, in
a reload, told as an `error` Notice) and the next one runs. `START_TIMEOUT` (30 s) and
`STOP_TIMEOUT` (5 s) are the defaults; the config files' `extensions.NAME.start_timeout` and
`extensions.NAME.stop_timeout` (positive seconds, beside `order`; never options a client sets,
refused on a branch and as an options field name) override them per extension, carried as
`ModelCatalog.timeouts` (`(start, stop)`, `None` for the default). One set for an extension with no
`start` (or `stop`) is a warning, ignored.

### reload (stop first)
`Driver.reload(extensions)` (async) · D32 §4 · amends C2

Refused, with nothing changed, unless every cursor is at rest with no effect out (`Busy`; it does
not wait) and no other reload runs, and if the new set does not fit (`DefinitionError`,
`ConfigError`). Then, with dispatching held: the extensions that leave are stopped (spawned tasks,
then `stop`, reverse order), the new set adopted, the new ones started in load order. An object in
both lists is neither stopped nor started. A failed start stops those this reload started and
leaves the kept extensions alone (`ExtensionLoadError`). Best effort for well-behaved extensions:
restarting is the safer path.

### lifecycle hooks, LIFECYCLE_HOOKS
`tau.LIFECYCLE_HOOKS` (`_protocols.py`); `LifecycleHooks` (`_lifecycle_hooks.py`, private);
`Hub`'s `seen` · D32 §4 (amended 2026-12-13) · new (0.19), **proposed, pending John**

An extension's optional methods, besides `start` and `stop`, that tell it what happened to a cursor
(`on_open`, `on_reopen`, `on_close`, `on_abort`) or to the session (`session_new`,
`session_reload`, `session_close`). Each is a coroutine function (else `DefinitionError`). They
are not hook points: core makes no job of them, they never run inside a step, and they never hold
up the call that caused them. Each is handed a **tree handle** bound to the extension (no
`Cursor`: no hook job is out for the cursor, so its own `move`, `write` and `set_auto` would be
refused), retired when it returns; the cursor is an argument. The cursor hooks are queued as the
driver sees the event and run one at a time on a task of the driver's, each extension's in load
order; a harness's quiet waits for them (`DriverState.queued`). A cursor hook,
`session_reload` or `session_close` that raises or outlives the extension's stop timeout is
reported as a `stop` is (stderr, and an `error` `Notice` `POINT failed: Type: msg`) and the next
one runs. Opens and closes are seen at one place: where the hub publishes what changed.

### on_open
`async on_open(tree, cursor)` · D32 §4 · new (0.19), **proposed, pending John**

A cursor was opened, by anyone (a client, a handle, a tool's sub-agent, a command, a reopen): run
once the hub has published it. Cursors a loaded session already has are not opened.

### on_reopen
`async on_reopen(tree, cursor, closed)` · D32 §4 · new (0.19), **proposed, pending John**

`cursor` reopens `closed` (a client's or a handle's `reopen`): after its `on_open`, once the closed
cursor's labels and reference are on it.

### on_close
`async on_close(tree, cursor)` · D32 §4 · new (0.19), **proposed, pending John**

`cursor` was closed: run **after** the close (it is in `closed()`, not in `cursors()`), so it
cannot stop or delay it. The abort a close begins with is not an `on_abort`.

### on_abort
`async on_abort(tree, cursor)` · D32 §4 · new (0.19), **proposed, pending John**

`cursor` was aborted, by a client's `abort` or a handle's: at once for a cursor that was at rest
(core does nothing then but turn auto-step off), and for a busy one once it is at rest with no
effect out. A `go_to` is not an abort, nor is a close's. `Jobs` uses it to end a job at rest
(D36 §3).

### session_new
`async session_new(tree)` · D32 §4 · new (0.19), **proposed, pending John**

Once every `start` has returned, at `Driver.start`, before the pump runs; for a loaded session
too (it is new to this driver). Run as a `start` is: within the start timeout, a `tell` to
everyone stands, `rest` and `close_cursor` are refused, and one that fails fails the start
(`extension 'X' did not start: session_new: Type: msg`), stopping what started.

### session_reload
`async session_reload(tree)` · D32 §4 · new (0.19), **proposed, pending John**

After a `Driver.reload` that succeeded: on every extension of the new set (kept and new), once the
new ones have started and dispatching is released. Not after a reload whose start failed.

### session_close
`async session_close(tree)` · D32 §4 · new (0.19), **proposed, pending John**

At `Driver.stop`, once every task is cancelled (cursor hooks still due are dropped), in reverse
load order, before the `stop`s. The driver is stopped: the handle reads and writes the tree, but
`rest` and `spawn` raise `ConnectionError`.

### TreeHandle.tell, TreeHandle.spawn, TreeHandle.reassemble, TreeHandle.send(images=)
Python `TreeHandle` · D32 §2, §4 · new

`tell(text, *, to=None, cursor=None, level="info")`: a `Notice` from the handle's extension about
`cursor` (`NoSuchCursor` if it is not open); `Cursor.tell` and `NodeHandle.tell` take `level` and
default `cursor` to their own. `spawn(coro)`: a task the driver owns for the extension; an exception in it
is an `error` Notice (`task failed: Type: msg`) and a traceback on stderr; cancelled and awaited
before the extension's `stop`; not an effect (a harness's quiet does not wait for it); on the loop
only. `reassemble()`: tools and commands assembled again from every extension, from the next job
dispatched; clients get `Commands` if the forms changed. `send(to, text, images=())` (TG-32): the
images held to the image rule at the call, as a client's `send` is (`ValueError`, `MissingImage`,
at most `MAX_INPUT_IMAGES`).

### cursor handle, node handle, tree handle
Python `Cursor`, `NodeHandle`, `TreeHandle` · retires `ExtensionAPI`

What a hook acts through, bound to its extension (which fills in `by`). A
node handle is a cursor handle without the cursor's own operations. Every
call goes into Rust at once. Both are a **tree handle**, which holds what they
share. Reads: `tree` (the `Tree` view: `node`, `walk`, `children`, `config_at`,
`lca`, `len`) and `cursor(c)` (a `CursorState`), plus `cursors` and `label`;
no flat copies of what those two already give. Writes that belong to no cursor: `append`
(`Machine::append`: a node under any parent, moving nothing), `open`,
`add_item` (an `ItemData.Extension` of this extension), `remove_item`
(`Machine::remove_item`: any item, wakes nothing), `set_label`,
`remove_label`, `closed()` (each closed cursor and its last node), `reopen(cursor)` (see
**reopen**), and `send(to, text)` (an *input* for cursor `to` authored by this extension,
`Extension(name)`, with `to`'s auto-step turned on, as `Client.send` does: the other cursor's
model is given the text as a `User` message; it needs no client). A cursor is oblivious to its
clients: no handle has a **client**. Each write tells the driver (`Changed`), which publishes the difference to its
clients. The tree handle also waits on and stops another cursor (D17 §3): `await rest(cursor)`
returns the *ending* of the cursor's last step once it is at rest with no effect out (after a
`send` to a cursor at rest, the step the send caused; to a cursor mid-step, the input waits and
`rest` may return that earlier step's ending with the input still pending, so `rest` before
`send` to be sure), or `None` if that is not known (it has not stepped since the session was loaded; endings are not
persisted), and `abort(cursor)` aborts its step as a client's `abort` does (cancels the sample
or calls, stops a command, declines open questions), safe from a sync tool's worker thread: it hops onto the loop and waits for it (for as long as the loop is
not run; `RuntimeError` if it is closed). `close_cursor(cursor)` (see
**close_cursor**) closes a cursor once it is aborted and at rest. `rest` and `close_cursor` are async only, so a sync
tool cannot call them. All three refuse (`ValueError`) the handle's own cursor (a cursor handle's `id`,
a node handle's `cursor_id`): waiting on or closing itself would never end, and aborting itself would cancel
the call; a tree handle with no cursor of its own refuses none. A cycle (A's tool waits on B
while B waits on A) is not detected: the user's abort is the way out. A node handle adds `ask` (to its batch's cursor) and `cursor_id`, the id of the cursor
whose batch it is (`id` is the batch's node; `TreeHandle.cursor(c)` already reads a cursor's
state, so the attribute is not `cursor`). A cursor handle adds `node`, `walk`,
`options()` (also on a node handle, at its node), `set_model(model)` (the model must be in the
catalog) and `set_options(**changes)` (the calling extension's own options, which folded with the
walk's must fit their type; see *config*; nothing is written otherwise), each a `Config` written
as a value (see *value node*) and returning the node the cursor is on,
`save_options(**changes)` (the same options written into the user's config file for every session
and read by the running driver at once, no node; also on a node handle, so a tool hook can save;
see *UserConfig*), `saved_options()` (the fields the user's config file itself sets of the
calling extension's options, as JSON values, and none of the project's, the overrides' or a node's;
also on a node handle; what an extension reads to add to a list option it saves, since `options()`
folds the layers and nodes in), `model(at=None)` (the qualified name of the model the cursor's branch is on, as its
next sample resolves it, or at node `at`; `ConfigError` if no `Config` on the walk names one or one is
malformed), `resolved_model(name=None)` (see *resolved_model*), `models()` (the catalog's qualified names, in file order, a tuple: what `set_model`
accepts), `tools()` (the names of the driver's tools, the extensions' included, in the order a
sample is offered them, a tuple: what `Subject.tools` accepts), `show(text)` (see **show**), `move(to)`, `write(body, delivers)`,
`set_auto(on)`, `tell(text, *, to=None)` (a `Notice` to client `to`, by default to every
connected client; dropped if `to` is not connected), and `ask`; its own `at`, `auto`,
`items`, `labels`, and `moves` are `cursor(handle.id)`. A handle's writes that
belong to no cursor pass the hook's cursor to core, so they skip their sync
only while a cursor hook job is out for it. They do it through a
`HandleWrites`; the public `Session.open`, `add_item`, `remove_item`,
`append`, `append_root`, `set_label`, `remove_label` take no `hook`, so a
frontend cannot name a cursor and skip the sync.

### HandleWrites
`tau._core.HandleWrites` (`HandleWrites(session, hook)`) · new

The same seven extension writes as `Session` (`open`, `add_item`,
`remove_item`, `append`, `append_root`, `set_label`, `remove_label`), bound to
the cursor whose hook makes them (`None` for a tool hook). While that cursor's
hook job is out they ride the phase's sync instead of syncing. Only the
handles hold one; it is not exported from `tau`, and it is a type apart
so the public `Session` cannot be given a hook to skip a sync with. It stays constructible from
Python (a `#[new]` taking `(session, hook)`) because `Cursor` builds it with its hook id; the
only caller is `_handles.py`, and nothing public takes a hook: `TreeHandle` (exported) has no
`hook` parameter and always binds `None`, which syncs, and `_core` is a private module (rule 4
keeps tests out of it). Not built: updating an item
in place, and a handle's `sample` of a
walk and running a tool with no step running (model.md §7; a running tool calls others with a
`ToolCaller`, D35).

### Poke, Now, Changed
Python aliases in `_handles.py` · new

`Poke = Callable[[], None]`: the driver's poke, which tells the pump a handle
call (`open`, `add_item`) may have woken a cursor. `Now = Callable[[], int]`:
the driver's clock in milliseconds, so a handle fills in `time`. `Asker` is the
driver's question call for one cursor (see **question**): `(text, expect, to, new_cursor)`. `Changed = Callable[[], None]` is the
driver's publish for a handle: a handle write calls it, and `Hub.sync` sends whatever changed.
`CursorWait = Callable[[int], Awaitable[None]]` is a driver call on a cursor that returns once it
is done: a handle's `close_cursor` and its `aborted` (`Leavers.until_left`).

### question
`tau._questions.Questions`, `OpenQuestion` (driver memory; not core) · retires
`request_user_action`, `Driver.respond`, `Driver.questions`, `Question`

`await handle.ask(text, expect=str, *, to=None)` on a cursor handle or a node handle (a tool
hook asks on its batch's cursor) returns the answer checked against `expect` and converted,
or `None` if declined. `expect` is any hint of the type language (**values**). A question has
an **id** (an integer, unique in the driver's life, never reused), its cursor, `to` (`None`:
anyone, the **pool**; or a client id), its text and the JSON Schema of its answer; clients see it as an
`OpenQuestion` in the cursor's `CursorView` until it closes. `Client.answer(question, value)`
answers it: the driver checks the value (a wrong one is a `ValueError` naming the problem to
the answering client, and the question stays open), the first good answer wins (a later one,
or an unknown id, is a `LookupError`), and a question `to` another client is a
`PermissionError` (while that client is connected). `None` declines. A question belongs to its
cursor, not to a client: it never declines for want of an answerer, and with no client connected
it stays open and blocks until someone answers. `to` says whom it is first for, only while that
client is **connected**: a question to a client that is not connected goes into the **pool** at
once (`to` becomes `None`, anyone may answer), and so does one whose client disconnects while it
is open (the cursor's `CursorView` is sent again, so the other clients see they may answer); it
stays in the pool if the client returns. Abort and go-to decline the cursor's open questions, and
any it asks later in that step: an abort leaves nothing answerable behind (the cursor may ask
again once its next step begins). The hook awaiting a question keeps its job out, so the cursor is busy
and core's busy rules apply (model.md §7). A question lives only while its `ask` waits: a hook
that gives up (`asyncio.timeout`, model.md Q9) or is cancelled removes it.

### OpenQuestion
`tau.OpenQuestion(id, to, extension, text, schema)` (`_events.py`) · D16, D22 · new

What a client sees of an open question (see **question**): `extension` is the name of the
extension whose handle asked (an `--answer` rule matches on it, and a frontend can say "permissions
asks"), `schema` is the JSON Schema of the answer with the named types' `"format"`. A plain frozen
value. `extension` was added before the protocol's first release, so no `PROTOCOL` bump (D21 §8).


## Effects and edges

### provider, model
retires backend (config key), `ProviderSpec`, `Model` descriptor,
`model_spec`

The **provider** is the Python adapter for one API family; it converts walks
to messages (`model.md` §10). It is long-lived (D15): the program that builds it
closes it. Its contract (`tau.Provider`): `name` (what a model's `provider`
calls it); `check(model) -> list[str]` (problems with the model's settings as this
provider reads them, empty if fine; a model whose `provider` is not its own is
one); `sample(walk, model, tools)` (an async stream of live deltas and whole parts,
then one `Finish`; `model` is the `ModelConfig` the driver resolved for this
sample, and the provider reads no node data); `aclose()`. Before each sample the driver
calls `check` and fails the sample (the cursor survives) if it returns problems; it closes
the `sample` generator when it stops reading. A part yielded while deltas are open must be
the part they were building (same kind, same text; a call: same id, tool and arguments),
and `Finish` may not come with deltas open; a violation fails the sample, and the open
text is saved. A part is yielded before
the first delta of the next part. If a sample is cancelled or fails, the driver
saves the text or thinking whose deltas arrived without a part.
Any exception from `check` or `sample` that is not a `SampleError` fails that one sample
(parts kept, `meta.error.internal` true, traceback to stderr); `sample` assumes `check` passed.
The **model** is a name, as its API spells it.
API keys are read from the provider's environ. A key holds only visible ASCII (`0x21` to `0x7E`);
the error names the variable or the literal, never the key.

**One-off call (a recipe, no API).** To ask a model one thing with no driver and no saved
session: `Session.create(config, system, now)` with no directory (in memory); append a `User`
node under the root with `session.append`; run `provider.check(model)` as the driver does, then
`async for item in provider.sample(session.tree.walk(node), model, []): ...` (`[]` offers no
tools). `model` is `catalog.resolve(name)` and `provider` is `builtin_providers(environ)[model.provider]`.
A runnable version is `examples/one_off.py`. The providers' request builders are private; this
is the supported path.

**Retries.** Neither the driver nor any provider retries (a cursor never spins). A wrapper
provider that does is `examples/retry.py` (`RetryProvider`); it reads `SampleError.status`,
`retry_after` and the `httpx` error in `__cause__`.

### ImageLimits, image_limits, the image check
`tau.ImageLimits(max_bytes, max_side)`, `Provider.image_limits` (optional), `tau._images` · D30 §6 · new

What one image may be for a provider's API: at most `max_bytes` bytes (the raw file; positive) and
`max_side` pixels on its longer side (`None`: no limit). A provider declares it as the optional
attribute `image_limits`, as it may offer `render`: OpenAI-compatible 20 MiB, Anthropic 3.75 MiB
and 8000 px, Gemini 15 MiB, the mock provider 20 MiB (D31; it echoes a user's images as
`[N images: mime WxH, ...]`). **The image check** (`tau._images`) holds
images to a model: none if its `ModelConfig.images` is false, none if its provider has no
`image_limits`, and each within them. The driver runs it on a tool's `Ok` with images (a misfit
becomes that call's `Err(why)`), on a client's input with images (D31: `input` and `send` raise
`ValueError` with why and add nothing), on the draft the `pre_input` hooks leave (a misfit halts
the step with why, as a hook's halt does), and on the walk before a sample (a misfit fails the
sample with a `SampleError` naming the node and the model).

### builtin_providers
`tau.builtin_providers(environ)` (module `tau._providers`) · D15 · new

The built-in providers by name, `{"openai": OpenAIProvider, "anthropic": AnthropicProvider,
"gemini": GeminiProvider, "mock": MockProvider}`: what the CLI and the examples give `Driver` and
`check_config`. `environ` is where the hosted providers look up keys. The caller closes them.

### OpenAIProvider
`tau.OpenAIProvider` · new

The provider for OpenAI-compatible `/chat/completions` (llama.cpp, vLLM, OpenAI).
Is handed the resolved `ModelConfig` as `sample(walk, model, tools)`; it parses no node data. The request carries `model`,
`messages`, `stream: true`, and `tools` when the driver offers any (no
`tool_choice`, no `parallel_tool_calls`); then `max_tokens` and the options below.
`tools` is `[{"type": "function", "function": {name, description, parameters}}]`,
built from each `Tool` for that sample only and recorded nowhere. Conversion: `System`
and `User` map to their roles (a `System` after the first non-`System` turn is a `user`
message `[system note: ...]`); an `Assistant` to `assistant` with its text and
`tool_calls` (`args_raw` sent as the `arguments` string); a `Results` that
follows its batch to one `tool` message per outcome (`Err(e)` is `Error: e`,
`Interrupted` is `Interrupted`); a `Results` that answers no batch to one
`user` message of `[tool result <id>: <outcome>]` lines. `Thinking` parts are
not sent back (this API takes none). Calls that are not runnable, or a batch
with no `Results` after it, are `[tool call <id>: <tool> <args_raw>]` lines of
text (the `partial_calls: text` markup), followed by `[reply stopped: <why>]`
for `Length`, `Interrupted`, and `Error`. A `Results` whose ids differ from
its batch's is a conversion error (Q11). The response is read as SSE;
`reasoning_content` or `reasoning` deltas (vLLM sends both, equal; two different texts is an error)
become `ThinkingDelta`s and then a `Thinking`, `content` `TextDelta`s and a `Text`,
`tool_calls` a `CallNamed` (once the id and name have arrived; arguments that came
first are held until then; before that a repeated id or name replaces the earlier one,
after it a repeat of the same is ignored and a different one is an error, which is what a
server that omits `index` or splits a name causes), `CallArgs`, and a `Call`. A choice with
`index` other than 0 is an error, and a chunk with more than one choice is refused: one choice is
read. A `delta.refusal` is text. Each delta is yielded as it
arrives; each part is yielded before the first delta of the next kind of part, or
when the stream finishes. `finish_reason` maps `stop` to `End`, `tool_calls` to `Tools`,
`length` to `Length`, `content_filter` to `End`; any other is an error. The
raw string is kept as `finish_reason` (via `Finish`). The request sets
`stream_options.include_usage` unless the option says not to, and the stream is read to
its end (usage comes after the finish) to fill `meta` with `model`, `id`,
`system_fingerprint`, `usage_raw` (the server's `usage` object as sent) and the
normalized `usage` `{"input", "output"}` from `prompt_tokens` and `completion_tokens`, with
`cached` from `prompt_tokens_details.cached_tokens` and `written` from
`prompt_tokens_details.cache_write_tokens` when the server sends them (a count it does not send is
absent, not 0; a LiteLLM proxy sends both for an Anthropic model, 0 on a miss; no `usage` at all if
the server gave no prompt and completion counts, or a cache count that is present but not a
non-negative integer). Once `finish_reason` arrives the reply is done: later content deltas are ignored and
any later failure (reset, error chunk, malformed SSE, no `[DONE]`) costs only the
meta not yet received. A `SampleError` carries the `meta` that had arrived. Fails with `SampleError`: a
non-200 status (the server's `error.message`), a transport error, malformed
SSE, an error object in the stream, a stream ending without `finish_reason`.
Parts begun before a failure are yielded first; a call cut off (no id or name yet, or arguments
unfinished) is not a part and is dropped, so its raw argument text is appended to the `SampleError`
message (D1). A non-200 response fails with `SampleError`
(`status` and `retry_after` are taken before the body is read, so a body that fails to
read keeps them) with `status` set and `retry_after` from the `Retry-After` header (whole seconds, or an
HTTP-date as seconds from now, 0 if past; anything else `None`); a connection error has
`status` `None`. No retry happens here. `name` is `"openai"`; its `check` requires a
`base_url` and reads exactly these options, refusing any other: `temperature`, `top_p`
(numbers), `reasoning_effort` (non-empty string), `include_usage` (boolean, default true;
some servers reject `stream_options`), `extra_body` (an object merged into the request body
last, for server-specific parameters such as llama.cpp's `cache_prompt`; `check` refuses
`model`, `messages`, `stream`, `tools`, `n`, any key the model's own settings already set
(`max_tokens`, `temperature`, `top_p`, `reasoning_effort`, and `stream_options` while
`include_usage` is true), and NaN or infinity anywhere inside it). `base_url` is the API root (such as
`http://host:8100/v1`): one ending in `/chat/completions` is a `check` problem. For llama.cpp,
`extra_body: {"return_progress": true}` makes the server report progress during a long prompt,
which keeps the read alive past the 300 s between-bytes timeout. For OpenAI proper, whose newer
models refuse `max_tokens`, leave `max_tokens` unset and set `extra_body: {"max_completion_tokens": N}`.
The `[system note: ...]` form is used for every `System` node after the first non-`System` turn. One `httpx.AsyncClient` serves every sample,
made on the first and closed by `aclose()`; a sample after `aclose()`, or one it cuts off,
fails with `ProviderClosed`. A client belongs to the event loop that made it: a sample
on another loop fails with a `SampleError`: build one provider per event loop (D15 D10). The response body is read to its
end, so the connection returns to the pool. Constructor: `transport`
(a test's `httpx.MockTransport`), `environ` (where keys are looked up),
`timeout`. The request is built inside `sample` and is not public.

### AnthropicProvider
`tau.AnthropicProvider`, name `"anthropic"` · D15 · new

The provider for the Anthropic Messages API (`POST {base_url}/v1/messages`, SSE; `base_url`
is the API root, `https://api.anthropic.com` when unset; one ending in `/v1` is a `check`
problem). Headers `x-api-key` and `anthropic-version: 2023-06-01`. `check` requires
`max_tokens` (the API requires it; there is no default) and a key (`api_key_env`), and
reads exactly these options: `thinking` (an object as the API takes it: `type` a string,
`budget_tokens` a count, `display` a string; `check` checks types and judges no values, which
are the API's, but `type` `enabled` needs `budget_tokens` of at least 1024 and below
`max_tokens`, and `display` `updates` and `block_binding` are refused: they need a beta header
this provider cannot send), `effort` (a non-empty string, sent as `output_config.effort`), `temperature`, `top_p`, `top_k` (newer models refuse these), `prompt_caching`
(boolean, default true: `cache_control: ephemeral` on the system text and on the last block of
the last message), and `extra_body` (merged last; may not set `model`, `messages`, `system`,
`stream`, `tools`, `max_tokens`, `thinking`, or a key the model's settings set; `context_management`
is refused too: it needs a beta header). Request: the first
`System` nodes are top-level `system`, one later is user text `[system note: ...]`; turns of
one role merge; `Thinking` parts are sent only with Anthropic replay data (`replay_for`), so
unsigned, cut-off and foreign thinking never go; a reply with nothing left to send is dropped;
a runnable batch is `tool_use` blocks (`input` the parsed `args_raw`, `{}` for none) and
`tool_result` blocks with `is_error`, but goes as text, with its results as `[tool result
<id>: <text>]` lines, when a call's `args_raw` is not a JSON object or, under `thinking.type`
`enabled`, the last assistant turn has no thinking to open with. A call id the API would refuse
is sent with bad characters replaced by `_` and a hash of the original added, alike in the
call and its result (ids are never shortened; whether the API limits their length is unverified).
A `User` node right after a `Results` merges into the same user message; the docs say that can
give an empty `end_turn`, which the provider drops, and the loop can repeat (D15 Open). Replay data: `{"type": "thinking", "signature": s}` on a `Thinking`
part (text is the block's `thinking`), `{"type": "redacted_thinking", "data": d}` on a
`Thinking("")`. Response: `thinking_delta`, `text_delta` as deltas; `tool_use` as `CallNamed`
then `CallArgs` (no arguments is `{}`); `stop_reason` maps `end_turn` and `stop_sequence` to
`End`, `tool_use` to `Tools`, `max_tokens`, `model_context_window_exceeded` and `pause_turn` to
`Length`, `refusal` to `End`; any other fails the sample. `meta`: `id`, `model`, `usage`
`{"input", "output"}` and, when reported, `cached` and `written` (`input` is `input_tokens` plus
cache reads plus `cache_creation_input_tokens`, `cached` the reads alone, `written` the writes
alone), `usage_raw` (the cumulative usage
as sent), `stop_details` when sent, and the `request-id` response header as `request_id` (on
failures too). The provider sends no `anthropic-beta` header, so `check` refuses what needs
one: `thinking.display` `updates`, `thinking.block_binding`, and `extra_body.context_management`. Errors: an HTTP error or `error` event is a `SampleError`
whose `status` is the response's, or for an event the status its `type` stands for (529 for
`overloaded_error`), with `retry_after` from the header. Client handling is `Connection`'s.

### _anthropic_request (the Anthropic request module)
`tau._providers._anthropic_request` · D15 · new

The walk as an Anthropic request, split from `_providers/anthropic.py` (which reads the
response) to stay under the file-size ratchet: `conversation(walk, manual_thinking, has_tools)`
gives `system` and `messages`, `tools_array`, and `breakpoints` the cache marks. It
applies `turns` and holds every rule above that turns a walk into text instead of failing it.
Private: the shapes may change with the next provider.

### _wire (the provider helpers module)
`tau._providers._wire` · D15 · new

What every hosted provider shares over HTTP: `retry_after` (a `Retry-After` header as
seconds, `None` when not finite), `sse_data` and `events` (the SSE events as JSON objects, reading the body to its
end), `error_text` (`HTTP <status>: <message>` from an `error` object, `typed` for
`<type>: <message>`), and the JSON and number checks `plain`, `non_finite`, `is_number`,
`is_count`, `count`. `Connection` holds the one `httpx.AsyncClient` a provider keeps (made on the
first sample, bound to the event loop that made it (a sample on another loop is a `SampleError`), closed by `aclose()`, after
which a sample raises `ProviderClosed`) and runs the sample loop: it POSTs, reads each event
into a `ReplyReader`, maps an `httpx` error or a bad status to a `SampleError` with `status` and
`retry_after`, and yields the parts left at a failure. A provider gives it only how its error
bodies read (`typed_errors`, `body_wait` for a wait inside the body, `meta_headers`) and a
`ReplyReader`: the one-response reader (`feed`, `done`, `stop`, `close`, `meta`) that each provider's
`_Stream` is. `close` never raises and never returns a partial call: a call cut off is dropped and its
raw text goes in `meta["cut_off_call"]`, which `Connection` moves into the error message. Once a reply
is done, `Connection` ignores what `feed` returns and reads only `meta`. Events are strict JSON (NaN
and infinity are invalid; a lone surrogate is a `SampleError`); `SampleError`s from a header or body
never quote the header; the `httpx` error is the `__cause__`. Private to the package.

### GeminiProvider
`tau.GeminiProvider`, name `"gemini"` · D15 · new

The provider for Google's `streamGenerateContent?alt=sse`. Built to the same contract as
`OpenAIProvider` (`Connection`: one client per loop, `ProviderClosed`, `status` and `retry_after`, the
ordering rule, `usage_raw`). `base_url` defaults to `https://generativelanguage.googleapis.com/v1beta`
(a proxy sets it); a key must be named (`api_key_env` or `api_key`; `check` says so; for an unset variable `tau config check` warns and sampling fails) and travels in the `x-goog-api-key`
header, never the URL. The URL is `<base>/models/<model>:streamGenerateContent?alt=sse`, the model
quoted for a URL; a model name that starts with `models/` is a `check` problem (the provider adds it).
Request: `systemInstruction` (the `System` nodes before any other node), `contents`
(`user` and `model`), `tools` (one `functionDeclarations` list, each tool's schema as
`parametersJsonSchema`), `generationConfig` (`maxOutputTokens` from `max_tokens`, then the
options), `safetySettings`, then `extra_body`. A `System` node later in the walk is a user
turn `[system note: <text>]` (`system_note`); a user or system turn with no text is dropped. A `Results` that follows its batch is one `user` content of
`functionResponse` parts, in call order, `{"result": text}` or `{"error": text}`, with the call's
`id` where the API gave one. A batch goes as text (the call markup, and its results as
`[tool result <id>: <text>]` user text) when a call's `args_raw` is not a JSON object, so a
cut-off call from another provider never fails the branch. A reply with nothing to send is
dropped and neighbouring same-role contents merge; text parts are never merged with each
other. `Thinking` is sent back only when Gemini signed it. A response `parts` that is not a list, a
part with more than one data key, or a `thought` that is not a bool fails the sample; metadata part
keys are ignored, and so are candidates after a `blockReason`. Switching to a Gemini 3 model in the
middle of a tool loop fails with a 400 (a call without a signature) until the next user text starts a
new loop; there is no fallback signature.

Response: a part with `thought: true` is `ThinkingDelta`s and one `Thinking`; other text is
`TextDelta`s and one `Text`; a `functionCall` arrives whole (`CallNamed`, one `CallArgs`, the
part). A `thoughtSignature` is the part's replay data `{"thoughtSignature": ...}`; it rides the
last chunk of the text it signs, often one with no text, and ends the part, so text after it
is a new part. On a call it sits on the `functionCall` part and the replay also holds the
`id` the API gave (`{"id": ...}`). A call with no id gets `gemini-` and a random UUID, and its
replay is `{"synthesized_id": true}`: a made-up id is never sent. A signature is sent back
only on the part it came from and only when `replay_for(part, "gemini")` returns data.
Replay that core cannot hold fails the sample. `finishReason`: `STOP` is `End` (`Tools` when
calls were made), `MAX_TOKENS` and `CONTINUATION` `Length`; `SAFETY`, `RECITATION`, `LANGUAGE`, `BLOCKLIST`,
`PROHIBITED_CONTENT`, `SPII`, `ESCALATION` and the image refusals `End`; any other fails the sample. A
`promptFeedback.blockReason` ends as `End` with the reason as `finish_reason` and the
block in `meta.promptFeedback`. `meta` holds `model` (`modelVersion`), `id` (`responseId`),
`finishMessage`, `usage_raw` and the normalized `usage`: `input` is `promptTokenCount`,
`output` is `candidatesTokenCount` plus `thoughtsTokenCount` (thinking is billed as output),
`cached` is `cachedContentTokenCount` (an absent count is 0, since Gemini omits zeros); there is no
`written`. From D26 T2 `input` also holds `toolUsePromptTokenCount` (see *usage facts*). An error event in the stream
(`{"error": {...}}`) fails the sample with its `code` as `status`. A non-200 response is a
`SampleError` with `status` and `retry_after` (the `Retry-After` header, else the body's
`RetryInfo.retryDelay`). Options (`check` refuses any other): `temperature`, `top_p`, `top_k`
(`top_k` an integer); `thinking`, an object of `include_thoughts` (bool; thought summaries are requested
only when true), `budget` (integer >= -1; Gemini 2.5) or `level` (a string; Gemini 3), not
both; `safety_settings` (a list of `{category, threshold}`, one per category); `extra_body`
(merged last; `contents`, `systemInstruction`, `tools`, and any key the model's settings set
are refused; its `generationConfig` merges into ours, and may not set `candidateCount`).
A walk ending in a `model` turn fails the sample before any request.

### MockProvider
`tau.MockProvider`, name `"mock"` · D15 · new

Hits no network and needs no key. It streams a reply as `TextDelta`s, a word and the
space after it each, with a delay before each; then yields the whole `Text` and a
`Finish` (`End`, finish reason `"stop"`) with normalized `usage` (word counts) in
`meta`. `check` refuses `base_url` and any option but `reply` (a string: the text to
stream, non-empty; default `mock: ` and the walk's last user text) and `delay_ms` (a
non-negative integer, default 30). `max_tokens` caps the chunks streamed and ends the
reply with the `Length` stop. Cancelling it mid-stream leaves an `Interrupted` reply
holding exactly the text streamed. It fails the sample if the walk has no user text
and there is no `reply`.

### tool, Tool
`tau.Tool` (protocol, `_protocols.py`) · retires `AgentTool`, `ToolDefinition`, `ToolInfo`

The contract the driver and providers depend on: `name`, `description`,
`parameters` (a JSON Schema object for the arguments), and
`async call(args_raw: str) -> Outcome`. The tool gets the call's raw JSON text
and validates it itself, answering `Ok(text)` or `Err(message)`; an exception it
raises is `Err(str(e))` for that call. Breaking the return contract (answering
`Interrupted`, a `str`, `None`) is a programmer error, not a call's failure, but a bounded one: the
driver turns it into that call's `Err("TypeError: tool 'x' answered ..., not an Ok or Err")`
(blamed on the tools, explanation on stderr); it costs one call, never the driver. A malformed
`args_raw` is the tool's to answer (or a `pre_tool` hook's, which may rewrite
`call.args_raw` before the tool runs; D7); neither the driver nor core parses it.
The driver checks each tool when it is built (`DefinitionError`).
Any object with these attributes is a tool, including one written in another
language (a PyO3 class); a plain function the driver describes is the other way
(see *function tool*), and a test drives a hand-written class through the `Harness`. Tools are the driver's, not the
history's: each sample is handed the driver's tools, and no `Config` or node
records them.

### function tool, ToolError, DefinitionError
`tau.ToolError`, `tau.DefinitionError` (a `TypeError`); `FunctionTool`,
`assemble_tools` (`_tools.py`, private) · D16 · new

The driver's `tools=` and an extension's `tools` attribute list plain sync or async functions as
well as `Tool` objects (an item with a `call` is a `Tool`; a function is described); the driver
makes a private `FunctionTool` of each when it is built (`assemble_tools`; D16 §2), so there is
no decorator and nothing to export. Name: the function's `__name__`. Description: its
docstring, `inspect.cleandoc`'d. `parameters`: an object schema from the type hints (the type
language, **values**), as a model is shown it (no `"format"`, no `"default"`); a parameter with a
default is not `required`; `additionalProperties` is false. A parameter is described with
`Annotated[T, "text"]`. `call` parses `args_raw`, checks the top-level keys and each value
against the annotation, then converts them all (so a `CursorId` of `"new"` opens its cursor only
for a call whose every argument passed), binds by keyword with the **injected parameters**, runs
the function, and requires a `str` back. The driver is the only caller. A sync function runs in a
worker thread, so it never blocks the loop; aborting the call stops waiting for it, not the
thread, which finishes and is discarded. A function that `functools.wraps` an async one counts as
async (`inspect.unwrap`).

`ToolError` is how a call fails (malformed JSON, missing, extra, or wrongly typed arguments, an
exception from the function, a non-`str` return); the call answers it as `Err(message)`, so the
model reads it. A tool function may raise `ToolError("msg")` itself: the call answers
`Err("msg")` exactly, with no type prefix (any other exception is `Err("Type: msg")`).

`DefinitionError` is the one error of building: a tool, command, extension, options type or
question that cannot be built. Its message names the extension, function and parameter: no
docstring, a missing or unsupported annotation, `*args`/`**kwargs`, positional-only parameters, an
`Annotated` with other than one `str`, an annotation that cannot be resolved, a default that does
not fit its annotation (`s: str = None` says to annotate `str | None`), an injected parameter the
function cannot have (a `Cursor` in a tool, a `NodeHandle` in a command), an object that is not a
`Tool` or an `Extension` (a missing or non-`str` `name`, `description` or `parameters`, a `call`
that is not callable, a misspelt `pre_*`/`post_*` attribute), two tools, commands or extensions
with one name, a function that takes a handle given as a driver tool, a `tools` or `commands`
that is not a sequence, an options type that is not a frozen dataclass of the language, and
`ask(expect=...)` of a type outside the language. `check_tools` and `check_extensions`
(`_protocols.py`) make the contract checks and return the tools by name (with the names of those
that take progress) and the extensions.

A function tool may return an `Image` or a `list` of `str` and `Image` as well as a `str` (D30
§5b, `tau._tools.returned`): the strings joined by newlines are `Ok.value`, the images follow in
order; anything else is an `Err` naming the type. Its images meet the same image check as
`read`'s.

### values, Kind, Context, Field, Form
`tau._values` (private), `Kind`, `Context`, `Field`, `kind_of`, `field_of`; `tau.Form`, `tau.Json` (`dict[str, object]`, what a schema or decoded JSON object is typed as) · D16 · new

The one type language: a Python type hint becomes a `Kind` holding its `schema` (for a
client, named types with `"format"`), its `model_schema` (without the format, which no
provider API accepts), `check(value, context)` (the problem as words, or `None`) and
`convert(value, context)` (what the function receives). A `Context` is what the named types
are checked against: the model catalog, and for the types looked up in the session, the
session and `new_cursor`, which opens the cursor a `CursorId` of `"new"` means (options are
checked with the catalog alone). A `Kind` is `session_only` if its values are looked up in the
session; `check_default` checks a Python default by shape only. A `Field` is a name, a `Kind`, its
default (if it `has_default`), and `nullable` (a `T | None` with no default: not required, `None`
when left out); `field_of(name, hint, default, has_default=)` makes one, and
`object_schema` / `check_object` / `convert_object` treat a tuple of them as an object: a
function's parameters, or an options dataclass's fields. `object_schema` carries each default as
`"default"` (a `Path` as its string) in the client schema, or, for an options form, the value now;
the model's schema has none. A `Form(name, description, schema, extension=None)` is what a client knows of
something it fills in: a command (`extension` is its owner) or an extension's options (the `name` is the
extension, `extension` `None`, as for `/config`; the
defaults are the values now); frozen, and not hashable, the schema being a dict. Its `qualified`
is `extension:name` for a command, the **qualified command name** nothing can take (D19 §7). A hint outside the
language, a default that does not fit it, or an `Annotated` carrying other than one `str` is a
`DefinitionError`. Supported: `str`, `int`, `float`, `bool`, `Literal` of `str` or `int`, `list[T]`,
`T | None`, `Annotated[T, "text"]` (the text is the schema's `"description"`),
`pathlib.Path` (a leading `~` is the home directory), and the named types. A `list[T]` default
may be a tuple, which a dataclass needs (it refuses a list); an options instance holds a list
either way, set or not. A JSON integer
given to a `float` is converted to one. A `CursorId` default of `"new"` is a `DefinitionError`: only a
caller may ask for a new cursor.

### named type, Model, CursorId, LabelName, NodeId
`tau.Model` (`str`), `CursorId` (`int`), `LabelName` (`str`), `NodeId` (`int`); `NewType`s · D16 · new

A closed set of hints checked in a context: a `Model` is in the catalog (by qualified
name; the only one an option may be, since it needs the catalog alone), a `CursorId` is an open cursor or `"new"`, a `LabelName` is an existing label, a
`NodeId` is an existing node. Each carries `"format"` `"model"`, `"cursor"`, `"label"`,
`"node"` in the client schema; `pathlib.Path` carries `"path"` (a string, converted to a `Path`,
not checked against the session). `"new"` is the only value with an effect: converting it opens a
cursor at the asker's node (the batch's node for a tool, the cursor's `at` for a question).

### injected parameter, Described, describe
`describe(function, what=, extension=, refused=)`, `Described` (`_functions.py`, private) · D16 · new

A parameter of a function that the driver fills and the model is never shown, found by
annotation alone (a parameter's name says nothing): `Progress`, `TreeHandle` or `NodeHandle` (the
batch's `NodeHandle`, bound to the extension that lists the function; only for tools listed on an
extension), and `Cursor` (refused for a tool; a command's). `describe` reads a function once into
a `Described`: name, docstring, the `Field`s of its arguments, the injected parameters by name and
kind, and whether it is async; commands use it with their own `refused` set (`NodeHandle`).
`invoke(function, described, arguments, progress=, handle=)` is the one place a described
function is called, for a tool and for a command: it fills the injected parameters and awaits an
async function or runs a sync one on a worker thread. What a handle tells the driver (`poke`,
`changed`) is routed back to the loop's thread by the driver, so a sync function may write through
its handle.

### command, CommandFailed
`tau.CommandFailed` (a `RuntimeError`), `Client.commands()` (a tuple of `Form`),
`Client.run(cursor, command, args)` · D16 · new

A plain function an extension lists in its `commands` attribute, offered to a person as `/name`;
the same function may be in `tools`. Described when the driver is built by
`describe(fn, what="command")`: injected `Progress` (each call is a `Notice`), `TreeHandle`, and
`Cursor`; `NodeHandle` is refused (`DefinitionError`). Its handles have no client (a command that takes both a `TreeHandle` and a `Cursor` is given the
one `Cursor` for both). Names are unique within an extension (`DefinitionError`) and `config` is taken; two extensions
may share one (D19 §7): every command has a **qualified name** `/<extension>:<command>` that nothing
can take, and the bare `/name` works while exactly one extension has it. `Client.run` takes either;
a bare name two extensions share raises `LookupError` (`/note is two commands: /a:note, /b:note`),
as does `commandline.parse` before any round trip (an unknown `/x:y` is `UnknownCommand`).
Load order never decides what `/note` does, and `tau` is not special: an extension adding `/model`
makes the bare `/model` ambiguous and `/tau:model` still works. Completion after `/` offers the bare
name of each unique command and the qualified names of shared ones, and after `/<extension>:` that
extension's commands. `Client.run` returns the command's result (`str | None`) when the command
has finished, and raises `CommandFailed`, whose message is the failure as `"Type: msg"`: as soon as
the command raises (see *Cursor command*), and `"Aborted: ..."` for one the cursor's abort or go-to cancelled. A command may raise `CommandFailed(message)` itself to refuse: the caller gets `message` as
written (no `"Type: "`, no traceback), with or without a `Cursor`, and a `Cursor` command's step does not fail. An extension whose commands come from files lists `rescan() -> bool` (`Rescanning`): the driver
calls it before it lists or runs a command, and it says whether `commands` changed; it compares
stats and reads nothing while nothing changed. A sync function runs on a
worker thread, as a tool does. A `Form` (**values**) is what a client knows of one: name,
docstring, and the JSON Schema of its arguments with the named types' `"format"` and each
default; fixed until the driver reloads. `run` checks `args` as values of the language (with the
session; `"new"` after the rest) and raises `LookupError` (unknown command), `ValueError`
(arguments), or `Busy`; nothing is opened or started for a refused call. Not the same as the
`pre_input` refusal of a `/…` input: a client that does not know a command sends the line as text.

### Cursor command
`Commands.before` (`_commands.py`) · D16 · new

A command that takes a `Cursor`. It runs as a **command's step** of that cursor: `run` keeps it in
memory and calls `Session.step(cursor, command=True)`, so it is `Busy` unless the cursor is at
rest (commands do not queue); the driver gives it to the step's `pre_step` job, where it runs with
the cursor's handle (also its `TreeHandle`) before the extensions' `pre_step` hooks. The step ends
when the command returns (D16 §2, 2026-11-26): auto-step is off while it runs (as for a go-to),
and after `pre_step` only `post_step` runs, so it ends `Done` (unless a hook halts or fails it)
and no `pre_input`, sample or tool runs in it, wherever the command left the cursor. A command
that wants the model to run turns auto-step on (`cursor.set_auto(True)`; `cursor.send` does it
too): the next step then starts at once from where the cursor stands, and samples or runs tools
as `decide` says. `abort` and `go_to` cancel a running command (and drop one not yet started),
whose job then answers without running the hooks (their `run` raises `CommandFailed`); a crash
loses a command that has not finished, and it is never re-run. A command that raises ends the step
`Failed` exactly as a failing hook does: the cursor's `hook_error` names `pre_step` and the
extension that lists the command, and the step goes straight to `post_step`, skipping the extensions' `pre_step` hooks and every later phase. Its `run` raises `CommandFailed` at once, before the cursor is at rest. A command with no `Cursor` runs at once as a task on the
loop, whatever the cursor is doing; with a `TreeHandle` bound to its extension.

### tau (extension), /model, /config
`tau._builtin.Tau` · D16 · new

The built-in extension, always first in the driver's list (its name is taken: a user extension
named `tau` is a `DefinitionError`; extension names are letters, digits, `_` and `-`, so `:`, `.`
and spaces cannot break `/ext:cmd`, `tau config set EXT.FIELD=V` or a command line). `/model <Model>` is a `Cursor` command that switches the
branch to a configured model (`Cursor.set_model`). `/config <extension> name=value ...` changes
an extension's options on the branch: its values are a mapping, which the type language has no
hint for, so it is not a function. `Client.commands()` lists a `config` `Form` (its one parameter
the extension, a `Literal` of those that have options; absent if none has any) so a frontend
learns of it, and `Client.configure(cursor, extension, values)` is the call: it checks the values
against the extension's options folded at the cursor's `at` (`ConfigError`, nothing written), then
writes a `Config` node as a step of the cursor, as a value (see *value node*: the same values
twice write one node), like a `Cursor` command (`Busy` unless at rest).
With `save=True` it first writes the values into the user's file too (`ExtensionOptions.save`;
see *UserConfig*), after the same checks, so a refusal writes neither the node nor the file.
`Client.run(cursor, "config", ...)` is a `ValueError`. A frontend reads the options of an extension
with `Client.options(cursor, extension)`: the `Form` whose defaults are the values now; a bare
`/config <extension>` shows it, and `commandline.parse` reads `/config <extension> limit=10`
by it (see *commandline*). The user's file is written by `save` (see *UserConfig*), never by a
`Config` node.

### options (extension)
`tau._options` (`ExtensionOptions`); `ConfigError` · D16 · new

An extension's `options` attribute names a **frozen dataclass**; each field is a hint of the
values language with a plain default (no `default_factory`; a `Model` is allowed and is checked
against the catalog, but not a `CursorId`, `LabelName` or `NodeId`, which are looked up in a
session that stored options do not have: use `int` or `str`). A field with no default must be
configured (a missing one is a `ConfigError`, and `check_config` reports it). Anything else is a
`DefinitionError` when the driver is built. A field's value at a node is the last one set: the
layers' `extensions.<name>` (`ModelCatalog.extensions`), then the `Config` nodes on the node's
walk, root to node, each setting only the fields it names (so a node can change `size` and leave
`mode`); there is no way to unset a field back to its default. `Cursor.options_of(name)` reads another extension's the same way (`ConfigError` if it is not loaded
or has none; `skills` reads `attachments`' `limit`). `handle.options()` returns the
dataclass instance at the handle's node (`ConfigError` if it does not fit; the type's own
`__post_init__` may refuse). `ExtensionOptions.save(extension, changes)` writes `changes` into
the user's file (`save_options`, which builds every extension's options from the layers with the
change) and gives the driver the catalog read again (`use_catalog`); `ConfigError` if the
extension has no options or the driver was given no `UserConfig`. `set_model`, `set_options`, and `configure` check the same before
writing: the options folded at the cursor's `at` with the new values must build. The fold of a
node (its `Config` nodes' last model and options) is computed once and shared by its descendants
that add no `Config`; `ExtensionOptions.model(node)` reads the model from it, for `Cursor.model()`
and `CursorView.model`. `ExtensionOptions.reload(extensions)` reads other extensions' options
types and forgets every fold (see **driver**). `Client.options(cursor,
extension)` returns a `Form(extension, description, schema)`: the schema of the options object,
each default the value now (a required option nobody set has none). `check_config(...,
extensions=)` is the check `tau config check` makes for the extensions it knows, and a program
that loads others can pass them.

### Handles
`tau._handles.Handles` · D16 · new

What the driver wires into every handle it makes (session, question call, clock, `poke`,
`changed`, options; and for D32's tree handle `spawn`, `reassemble`, the image rule of `send`,
and `starting`, whether the running code is an extension's `start`), with `lifecycle(extension)`
(a start's tree handle, live until stop), with `cursor(id, extension, runner=None)` (`runner`: the client of the
command it runs), `node(cursor, id, extension)` and `tree(extension, client)`: one place that
builds them, for hooks, tools and commands alike.

### complete, named type completion
`Client.complete(cursor, named, prefix)` · D16 · new

The values of a named type that start with `prefix`, as **completion items** (`Completion`,
D32 §1; their labels and details per kind below): `"path"` (the driver's
machine, relative to its working directory, a leading `~` the home directory as typed; only
directories and regular files, through links: no dangling link, no FIFO; a directory ends with `/`; a hidden name only if
the prefix starts with `.`; a missing or unreadable directory has none), `"model"` (qualified
names), `"cursor"` (open ids, then `"new"`), `"label"`, `"node"` (the cursor's walk, newest
first). Any other name is a `ValueError`. No extension code runs, so completion cannot hang or
raise on an extension's account. Labels and details: a path is labelled with its name alone and a
regular file detailed with its size (`4.2 kB`); a model detailed with `model_detail` of its
`ModelInfo` (`anthropic · 200k ctx · images · $3/$15`, see *models*); a cursor labelled with its labels after its
id (`3 main, review`) and detailed with where it is (`node 42 · busy`), `"new"` with `a new cursor
here`; a label detailed with its cursor (`cursor 3 · node 42`, `closed cursor 3 · node 42`); a
node with its **node summary**.

### models, ModelInfo, ModelPrice, model_detail
`Client.models() -> tuple[ModelInfo, ...]`, `tau.ModelInfo`, `tau.ModelPrice` (`_model_list.py`: `model_list`, `listed_from`, `model_detail`, `PRICED_BY`) · D32 §8 · new

What a client may know of the driver's models, since a `Config` node holds only a qualified name
and a client reads no config file. **`models()`** answers one **`ModelInfo`** per model of the
driver's catalog, in config order: `name` (the qualified name; what `CursorView.model` holds),
`provider`, `context_window`, `max_tokens`, `images` (the `ImageLimits` one image is held to, when
the image rule lets the model take images: `images: true` on a provider with `image_limits`;
`None` otherwise), `price` and `default` (it is the catalog's `default_model`). The fields are an
**allowlist** written out in `model_list`: no `base_url`, `api_key`, `api_key_env`, `options`,
`image_tokens` or other section ever reaches a client. **`ModelPrice`** is a price as exact
decimal text in USD per million tokens (`input`, `output`, `cache_read`, `cache_write`,
`cache_write_1h`, the last `cache_write` when not given): the `price` of the loaded `usage`
extension's (`PRICED_BY`) section of the model, built by its own `model_options` type
(`ExtensionOptions.model_options`; `ExtensionOptions.section_type` says whether it declares one),
so usage stays a leaf (D28 §6); without `usage` no model is priced, and a section it refuses, or a
`price` of another shape, is a `ConfigError` naming the model. The catalog is the effective one
(every layer, `--set` included). The answer changes at `Driver.use_catalog` and at a reload that
changes `usage`; a change in what `models()` reads (**`listed_from`**, and usage's
`model_options` type) sends `Commands`, on which a client calls `models()` again. **`model_detail(info)`** is a model on one
line (`anthropic · 200k ctx · images · $3/$15`): the `model` completion's detail.

### Completion, completion item, DETAIL_WIDTH, node summary
`tau.Completion`, `tau.commandline.Completion` (`_complete.py`), `node_summary` · D32 §1 · new

One thing that could finish what is being typed: `value` (inserted or sent; it replaces the word
whole, quoted on a command line), `label` (what a list shows instead; `None`: `value`), `detail`
(one line beside it, dimmed; `None`: nothing). Neither holds a newline, and `detail` is cut at
`DETAIL_WIDTH` (80) characters with `…`. What `complete`, `complete_line`, `values` and
`completions` answer; on the wire `{value, label, detail}`, only `value` required. In `values`
a list item's `value` is the whole list text and its `label` the item; on a command line an
item's `label` is its own, else the unquoted value, and a command name is detailed with the first
line of its description and its extension. The **node summary** is a node in one line, its kind
and what it says first (`User · fix the parser…`, `Results · 2 calls`, `Config · model x`,
`System`, `Custom · todo`, an undo marker `Custom · undo /clear`), cut at `DETAIL_WIDTH`: a
`node` item's detail, and each line of `/tree`.

### commandline
`tau.commandline`: `parse`, `completions`, `value`, `values`, `Parsed`, `UnknownCommand` · D16 · new

The pure parts every line-based frontend shares. `parse(line, commands, options)` reads a line
that starts with `/` as shell words: `Parsed(command, args, missing, extension, save)`. A `name=value`
word sets the parameter of that name; the other words fill the remaining parameters in order,
except that the last parameter, when it is a plain `str` or a `str | None` (not a `Literal` or a
named type), takes the rest of the line from the word that would fill it, as typed, quotes
included; a list takes comma-separated items, or a JSON array when the text starts with `[`; each word is converted by the parameter's schema (`int`,
`float`, `true`/`false`, a `Literal`'s values; a named type is a string or integer). `missing`
lists the required parameters not given, for the frontend to ask. `UnknownCommand` (a
`LookupError`) names a command there is not, so a frontend can warn and send the line as text;
a bare name that two extensions' commands share is a plain `LookupError` ("/note is two
commands: /a:note, /b:note"), which a frontend shows, not sends; `/ext:name` names one exactly;
`ValueError` for anything unreadable. `/config <extension> name=value ...` is the one line that is
not a command's: the words after the extension are read by that extension's options `Form`, which
the frontend passes as `options` (by extension name; the `config` form lists the names, and
`Client.options` gives each). Then `command` is the options form, `args` the options to change,
and `extension` its name; with no `args` the line asks for the form. The flag `--save`, anywhere
after the extension, sets `save`: the call is `Client.configure(..., save=True)`, which writes the
values into the user's config file for every session as well as the branch (`--save` with nothing to
save is a `ValueError`; it is typed, not completed). `Parsed.run(client, cursor)`
makes the call, `Client.run` or `Client.configure`, and returns the result.
`value(text, schema)` reads one value of any schema, and `async values(schema, prefix, client,
cursor)` says what could finish it; both serve a command's argument and a question's answer
typed as text alike (`new` for a `CursorId` question). `async completions(line, commands, client,
cursor, options)` says what could finish the word being typed, each a whole word (quoted if
needed): command names after `/` (bare for a command only one extension has, qualified for a
shared one; after `/ext:`, that extension's), then `values` of the parameter (a `Literal`'s values,
`client.complete` for a named type), the extensions after `/config `, and their options. The
driver's check stays the authority; this only spares a round trip.

### assemble_tools
`tau._tools.assemble_tools(tools, extensions)` · D16 · new

The driver's `tools=` followed by each extension's `tools` attribute (a sequence of plain
functions, made `FunctionTool`s, and `Tool` objects), with the extension that lists each; the
driver then runs `check_tools` over the whole.

### check_extensions
`check_extensions` (`_protocols.py`) · new

Raised as a `DefinitionError` by `Driver.__init__` for an object that is not an `Extension`,
naming it: a missing, non-`str` or empty `name`, a `name` that is not letters, digits, `_` and `-`
(`_protocols.EXTENSION_NAME`; D19 §1), two extensions with one name, or any attribute
(method, field, class attribute) named `pre_*` or `post_*` that is not a hook point or is not
callable. A module with a `name` is an extension (D16 §6).

### call_id keyword, tool keywords
`_protocols.TOOL_KEYWORDS`, `_protocols.tool_keywords(tool)` · D15 · new

A hand-written `Tool` opts in by giving `call` a parameter named `call_id`;
the driver passes the call's id by keyword: the `id` of the `Part.Call` in the `Assistant` node,
the same value as `CallDraft.id` and `ToolProgress.call_id`. It is a label, for a tool that runs
elsewhere to tie what it logs to the call in the log, not a key: the id may repeat across batches
(see **progress callback**), and two cursors' batches can run at once, so only `(batch node,
call_id)` is unique, and the tool is not given the batch. A tool that must tell its calls apart
makes its own ids. The **tool keywords** are the optional keywords a
`call` can take, `TOOL_KEYWORDS` = `("progress", "call_id")`; `tool_keywords(tool)` finds them in
one pass (it replaces `takes_progress`), and `check_tools` returns, for each tool that takes any,
the `frozenset` of them, so the driver reads the signature once. One that is positional-only is a
`DefinitionError`, as is a `*` or `**` parameter of the name; a catch-all `**kwargs` opts in to
nothing. A tool made from a function (`FunctionTool`) takes neither keyword: it is given
`Progress` by annotation and has no call-id annotation, since a new injected type would be a new
public concept for every tool and command; a function that needs its id is a `Tool` object.

### check_meta
`_protocols.check_meta(meta)` · new

What `Finish` and `SampleError` check `meta` with: `None`, or the text of a strict JSON
object. `TypeError` for a non-`str`, `ValueError` for text that is not a JSON object
(`NaN` and `Infinity` are not JSON).

### base tools: ReadTool, WriteTool, EditTool, GrepTool, FindTool, BashTool, base_tools
`tau.ReadTool` and the others, `tau.base_tools(cwd, ...)` (`_base_tools.py`) over `crates/tau-tools`, bound by `tau-py/src/tools.rs` · new

Six `Tool`s whose logic is Rust (`tau-tools`: filesystem and process IO, no
PyO3) and whose `call` runs it on a worker thread with the GIL released, so
calls run in parallel (also on a free-threaded build) and never block the
loop. `base_tools(cwd)` returns all six, in the order of the table. A session the shared start opens gets
them from the `base_tools` extension (next entry); a program that builds a `Driver` itself passes
`tools=base_tools(cwd)`. `cwd` (default: the current
directory, which must exist: `NotADirectoryError`) is what relative paths and
the shell's working directory are relative to. An expected failure (bad
arguments, a missing file, a nonzero exit) is `Err(message)`; nothing is raised out of `call`. The arguments
are strict: an unknown or missing field is an `Err`.

| tool | parameters | does |
|---|---|---|
| `read` | `path`, `offset` (1-based line, default 1), `limit` (lines, default: as many as fit) | A text file, verbatim, scanned in buffer-sized pieces (a file of one huge line costs the output window, not the file). `Err` for a missing file, a directory, a pipe, device or socket, an offset past the end, a binary file (NUL bytes) that is not an image. A PNG, JPEG, GIF or WebP file (by its first bytes, not its name) is read whole and answered as `Ok("[image <path>: <mime> <W>x<H>, <N> bytes]", [Image])` (D30 §5); `offset` or `limit` with an image, or an image over `max_image_bytes`, is an `Err`. When `limit` or the byte limit stops it short of the end, a last line `[showing lines A-B; offset=N continues]` is appended; after a byte cut, `B` is the last kept line. It stops reading as soon as the limit is passed and writes no overflow file: the file it reads is already on disk. If not even the first line fits, its start is shown and the last line says `[line N is cut at byte B; read cannot show the rest (use bash: cut -c or tail -c); offset=N+1 continues after it]`: `read` has no way to reach past the first `B` bytes of one line. Opened with `O_NONBLOCK` and judged by `fstat` of the open file. Bytes that are not UTF-8 become U+FFFD and a line says so. |
| `write` | `path`, `content` | The whole file, UTF-8, atomically (a temp file beside it, then a rename), creating parent directories, following a symlink (dangling or not). Answers `Wrote N lines (B bytes) to <path>` (`1 line` in the singular). The new file gets the mode of the one it replaces before any content is written; the file and then the directory are synced. Hard links to the old file, its owner, group and ACLs are not kept. |
| `edit` | `path`, `old_string`, `new_string`, `replace_all` (default false) | One exact search and replace in one existing file. `old_string` (not empty, not equal to `new_string`) must occur exactly once, or `replace_all` changes every occurrence (non-overlapping, left to right). No occurrence: `Err` `old_string not found in <path>: it must match the file exactly ...`; several without `replace_all`: `Err` `old_string occurs N times in <path> (lines 1, 4, 9; the first five, then "and N more"): add the lines around the one to change to make it unique, or set replace_all ...`; the file is not touched in either case. Line endings: in a file whose every line break is CRLF, the `\n` in `old_string` and `new_string` stand for CRLF (the model cannot see the `\r`); any other file, mixed endings included, is matched byte for byte. The rest of the file, a missing final newline included, is kept byte for byte. `Err` for a missing file (`file not found: <path> (edit changes an existing file; write creates one)`), a directory, a file that is not a regular file, and a file that is not UTF-8 (`<path> is not valid UTF-8 (the first bad byte is at offset N)`). Written as `write` writes (a new file beside it, renamed over it, symlink followed, permission bits kept); edits of one file wait for each other (a process-wide lock on its canonical path, from read to rename), so two in one step both land; paths are a default, not a sandbox. Answers `Replaced N occurrence(s) in <path>` then a unified diff (`--- <path>`, `+++ <path>`, hunks of 3 lines of context, git's `\ No newline at end of file`), built from the replaced spans, not by a diff search. The diff is limited like `grep`'s (head kept, the whole saved). Its `Err`s are the model's to fix, never a guess. |
| `grep` | `pattern`, `path` (file or directory, default `cwd`), `files` (list; overrides `path`; searched as named), `ignore_case`, `exclude` (not in the schema: regular expressions over absolute paths, made from the rule's glob; the walk leaves out a file whose path, or whose real path, matches, and does not enter a directory that matches, and the answer ends `[N path(s) left out of this search: ...]`; set by the permissions hook), `glob` (a filter of a directory walk: the file name, or the path below the searched directory if it has a `/`; ignore rules still apply; not with `files` or a file `path`) | The Rust regex engine of ripgrep over a parallel, ignore-aware walk: `.gitignore` (in any tree, git repository or not), `.ignore`, hidden files and binary files are skipped. One `path:line:text` per match, path relative to the tool's working directory (not the searched path), sorted by path then line; a line is cut at 500 bytes (before decoding) with ` [+N bytes]`; a file with a line over 16 MiB (the searcher's heap limit) is not searched and is named in the could-not-search note. The search stops once the matches held reach the overflow cap, and a note says that some files were not searched. No match: `No matches found in N file(s)`. Notes add last lines: `[skipped N binary file(s)]` (the names, for files named explicitly), `[matching in F stopped at a NUL byte at offset N; ...]` (binary detection works a buffer at a time), an invalid-UTF-8 note, `[N paths could not be searched; first: ...]`. |
| `find` | `pattern` (a glob, not empty), `path` (a directory, default `cwd`), `exclude` (as `grep`'s, not in the schema) | The files under `path` whose name matches the glob, on `grep`'s walk (the same code: `.gitignore` in any tree, `.ignore`), except that hidden files and directories are listed and entered (`.env`, `.github/`), `.git` below `path` never.  A glob without a `/` matches the file name at any depth (`*.rs`); one with a `/` matches the path below `path` (`src/**/*.rs`; `**` also matches no directory, so that glob lists `src/lib.rs` too). Lists files and symlinks (not followed), not directories. One path per line, relative to `path` (not to `cwd`), sorted bytewise; head kept past `max_output`, the whole list saved, as `grep`; the walk stops once the paths held reach the overflow cap and a note says so. No match: `No files found matching "<pattern>"` (an `Ok`). `Err` for an empty, invalid or absolute glob (a glob is relative to `path`: the message says to pass the directory as `path`), a missing `path`, a `path` that is a file. Notes add last lines: an invalid-UTF-8 note, `[N paths could not be read; first: ...]`. |
| `bash` | `command`, `timeout` (ms) | `bash -c command` in `cwd` as a session leader (no controlling terminal; `setsid` runs in the child before `exec`, so the session exists when the call starts), stdin closed, stdout and stderr on one pipe so they arrive in the order written. Exit 0: `Ok(output)`. Otherwise `Err(output + "\n\n" + "command exited with code N")` (or `killed by signal N`, `timed out after N ms and was terminated`). A `timeout` over the tool's maximum is an `Err` stating the maximum. The one `unsafe` block of the workspace is here (`pre_exec`); the workspace lint is `deny`, not `forbid`, for that. |

`write` has no output limit: its answer is one short line. The other five
share the *output limit*.

### output limit, max_output
`max_output=` on `ReadTool`, `EditTool`, `GrepTool`, `FindTool`, `BashTool`, `base_tools` · new

The most bytes of text the model gets from `read`, `edit`, `grep`, `find` or `bash` (`read` only stops; it saves nothing): 10_000 by
default, at least 1. It bounds the *kept text*; the truncation note is extra.
Output at or under the limit is returned whole and writes no file.

### kept end
`Keep::Head`, `Keep::Tail` (`tau-tools/src/limit.rs`) · new

Which end of an over-limit output the model keeps. **`read`, `edit` (its diff), `grep` and `find` keep the
head** (`read` through `Sink::unspilled`, a sink that saves no file and adds no note) (the start of a file, the first matches); **`bash` keeps the tail**
(errors and the result of a command land at the end). A judgment call of the
implementation, for John to overrule: it is one argument to `Sink::new` per
tool. Cuts fall on line boundaries and never inside a UTF-8 character. If not
one whole line fits (a single line longer than the limit), the cut is on a
character boundary instead and the note says so.

### overflow file, overflow_dir, max_overflow
`overflow_dir=` (default `$XDG_RUNTIME_DIR/tau` when that is set, else `<temp dir>/tau-<euid>`, e.g. `/tmp/tau-1000`; chosen by `Limits::default_dir`), `max_overflow=` (default 64 MiB) · new

When `grep` or `bash` output passes the limit, the output (everything the tool would
have answered, not just what it kept) is written to `<overflow_dir>/<id>.out`, `id`
being 8 random characters from `a-z0-9`. `read` writes none (see `read`). The
directory is created `0700` if missing. It must be a directory (not a symlink), owned
by the effective uid, with `mode & 0o077 == 0` (Windows: not a reparse point, owned by the user or the token's default owner, and every ACE that grants anything names the user, that owner, SYSTEM or Administrators; `PrivateDir` in `limit/windows.rs`, which holds the directory's handle without delete sharing while files are made in it by path). Nothing is checked at construction: a
directory that fails is found when the first file is needed, by opening it with
`O_DIRECTORY|O_NOFOLLOW`, checking it with `fstat` on that fd, and creating the file
relative to the fd with `openat`, so a path swapped in between cannot redirect it, and
another user's squatted `/tmp/tau-<uid>` costs the overflow file and never startup. A
directory that cannot be used, or a file that cannot be written (disk full), does not fail
the call: the answer keeps its text and its exit code, and the note says `the full output
(N bytes) was not saved: <reason>` (`was not saved after B bytes` when the file held `B`
bytes when the write failed); the command of a `bash` call runs on. Files are created `0600` with `O_EXCL`, so an existing file is
never touched. Whenever the directory is opened, files in it older than a day whose names are
the ones we generate (`<id>.out`) are removed (best effort). For `grep`, the file holds all matches (without a trailing newline);
for `bash`, stdout and stderr interleaved, without the exit-code trailer. The file holds
at most `max_overflow` bytes (at least `max_output`); bytes and lines past it are still
counted, and the note says the file holds only the first part.

### truncation note
`limit.rs` · new

One bracketed line telling the model what it did not get, after the kept text
(head) or before it (tail):

```
<kept lines>
[truncated: 2 lines omitted after these; full output (20 bytes) is in /tmp/tau-1000/k3x9a0bz.out]

[truncated: 2 lines omitted before these; full output (20 bytes) is in /tmp/tau-1000/k3x9a0bz.out]
<kept lines>
```

`1 line` in the singular. When the file was capped, the part after the line count reads `; the output is N bytes but <path> holds only the first 64 MiB]` (`N bytes` if not a whole number of MiB). When a single long line was cut short, `, and one
long line cut short` follows `these`. Lines are counted as newlines plus one
for a last line without a newline. Kept text that had bytes that are not UTF-8 shows them as U+FFFD and gets one more line, `[invalid UTF-8 in the output was replaced with U+FFFD]`, on the same side as the note.

### BashRun, kill
`tau._core.BashRun` · new

A started `bash` command. `Bash.start(args_raw)` spawns it as a session leader
(so its process group id is its pid) and never raises (a bad call is a
`BashRun` whose `wait` answers `Err`); `wait()` blocks, GIL released, and answers
the `Outcome`; `kill()` does not block and may be called from any thread, any
number of times. Ending a command, by `kill()` or by the timeout, is: SIGTERM to
the process group and every other process of the session, then SIGKILL after the grace period (`kill_grace_ms=`, default
2000), so the shell, its pipeline and anything it backgrounded die together.
The shell is waited for without being reaped (`waitid` with `WNOWAIT`, so its
pid cannot be reused), the rest of its group is killed, and only then is it
reaped; the SIGKILL is repeated, scanning the process table for the session id, until no live process of the session is left. How the table is scanned and the exit seen is the platform's (`tau-tools/src/session/`): Linux reads `/proc/*/stat` and waits with `waitid(WNOWAIT)`; macOS lists pids with libproc, asks `getsid` and `proc_pidinfo` (a zombie is not live), waits with a kqueue (`EVFILT_PROC`, `NOTE_EXIT`), and signals each live process of the session rather than the group, since `killpg` answers EPERM there once the group's leader is an unreaped zombie. A process that has called `setsid` itself leaves the session and is out of reach. Every member of the session is signalled even when one signal fails (EPERM, say); the
first failure other than "no such process" is appended to the answer as a trailer, which
keeps the output and the exit code, and is never a panic. `timeout_ms=`
is the timeout of a call that gives none (30_000); `max_timeout_ms=` (600_000)
the most a call may ask for. `BashTool.call` kills when it is cancelled and waits
for the command to be gone before the `CancelledError` goes on, and gives each
call a thread of its own. Kill and timeout run on threads of the Python process, so a
program that runs base tools must turn SIGTERM and SIGHUP into the same cancellation as
SIGINT (`loop.add_signal_handler` cancelling the main task; `run_until_signalled` in
`examples/common.py`): a process that simply dies leaves the command running in its own
session with no timeout. `bash` runs on Linux and macOS; on Windows building `BashTool` raises `OSError` naming the platform, `base_tools()` returns the other five, and the Rust side is `bash_unavailable.rs` (the same API; `Bash::new` is the error). Which shell Windows gets is not decided (docs/plan.md, Phase 9).
The description tells the model that background jobs (`&`, `nohup`) are killed when the
command ends and no process outlives a call; those of `read`, `write` and `grep` that
the working directory is a default, not a sandbox. A process of a session of its own that holds
the output pipe open is not killed: the pipe is read for 250 ms after the shell
exits and then closed, and the answer says "a process outside the command's
session still holds the output open" (an `Ok` with a note after a normal exit).
A `BashRun` dropped without `wait` kills its session.

### BashConfig
`tau_tools::bash::BashConfig` · new

The three times of the `bash` tool, in milliseconds: `default_timeout_ms` (a
call that gives no `timeout`; 30_000), `max_timeout_ms` (the most a call may
ask for; 600_000) and `kill_grace_ms` (SIGTERM to SIGKILL; 2_000). All at least
1, the default not over the maximum. Python: `timeout_ms=`, `max_timeout_ms=`,
`kill_grace_ms=`.

### Limits
`tau_tools::Limits` · new

What `grep` and `bash` share: `max_bytes` (the output limit), `dir` (the overflow
directory) and `max_overflow` (the cap of the overflow file). Built by
`Limits::new(max_bytes, max_overflow, dir)`; refuses a zero limit and a cap below the
limit, and checks nothing about `dir` (see the overflow file). `Limits::default_dir()` is
the directory when the caller names none. `read` has no `Limits`, only a byte limit.

### Finished
`tau_tools::limit::Finished` · new

What a `Sink` answers: `text` (the kept text with its notes), `kept_lines`
(lines shown; a cut-short line counts as one), `kept_bytes` (bytes of text shown, without notes), `truncated` (the output passed
the limit) and `cut_line` (the one line shown is only the start of a line). Used
by `read` to word its continuation hint. A `Sink` also answers `is_over` (more than
the limit pushed; `read` stops reading then) and `total` (bytes pushed).

### Cancel
`tau._core.Cancel` · new

A flag. `Read.run` and `Grep.run` take one; `ReadTool.call` and `GrepTool.call`
set it when they are cancelled, and the read loop and the grep walk (and its
searches, per match) check it and stop with an `Err`.

### Read, Write, Grep, Bash (`_core`)
`tau._core.Read` and the rest · new

The native engines under the base tools: `__new__(cwd, max_output, overflow_dir, max_overflow)`
(`Read`: `cwd, max_output`; `Write`: `cwd` only; `Bash`: also `timeout_ms`, `max_timeout_ms`, `kill_grace_ms`); every argument is
required, the defaults being the Python classes', `name`, `description`,
`parameters_json`, and `run(args_raw, cancel) -> Outcome` (`Write`: no `cancel`; `Bash`: `start`). A bad
constructor argument raises `ValueError`. Python code uses the `Tool` classes
above instead.

### Finish
`tau.Finish` (`_protocols.py`) · new

What a provider yields last: `Finish(stop, reason, meta)`, the normalised `Stop`,
the provider's own string (`None` if it has none), and the response `meta`
(`None` if none; otherwise strict JSON object text, checked on construction:
`TypeError` for a non-`str`). The
driver builds the reply draft with all three. A provider that reports usage puts the
normalized `usage` in `meta` as `{"input", "output"}` token counts with `cached` and `written`
when reported (D15, D24 M6), beside its
own fields (D15; the mock and all three hosted providers do so; the hosted providers keep the raw
`usage` object as `usage_raw`).

### extension
retires `ExtensionRunner`, `ExtensionState`, bucket

A Python module registering hooks and tools. No special standing in core. It has a
non-empty `name`, unique among a driver's extensions, and hooks that are methods named for
their hook points (`tau.Extension` is the `Protocol`).

### frontend, client
retires head, `Backend`, `RemoteBackend`

A program that drives sessions and shows events (`tau serve` first). A **client** is what such a
program holds: a `Client`, with an id.

### Client, LocalClient
`tau.Client` (a `Protocol`), `tau.LocalClient` (made by `Driver.client(id, *,
buffer=256)`; `_client.py`) · D16 · new

A frontend's whole view of a session (in process, or over the wire as a `RemoteClient`); it never
touches `Driver` or `Session`. Async calls that
act as the client (`input` and `send`, each with optional `images` (D31, see *ImageInput*), `remove_item(cursor, item)` (D23 ruling 4: takes back an
`Input` item this client added and the cursor has not delivered; `LookupError` once it has,
`PermissionError` for another's; wakes nothing), `step`, `go_to`, `set_auto`, `abort`, `open`,
`set_label(cursor, label)`, `remove_label`, `set_reference(cursor, node | None)` (D39, proposed: a cursor's reference, which `CursorView.reference` shows; `NoSuchNode`, `CursorClosed`, `NoSuchCursor`), `close_cursor`, `reopen`, each with the client's id as `by: Frontend(id)` where
the driver takes one; `go_to`, `abort` and `close_cursor` return nothing), `watch`, `answer`, `commands`, `run`
(returns the command's result), `options`, `configure`, `complete` (see *command*, *options
(extension)*, */config*, *complete*), `models` (see *models*), `parse_line` and `complete_line` (the command line, read and
completed on the driver; see *parse_line*), the reads `node`, `nodes`, `walk`, `children`,
`image` (D31: an image's bytes as base64, see *ImageInput*), `close`, and one event
stream: the client itself is an async iterator of `Event`. Each call is documented once, on
`Client`, which is made of two private protocol parts so that no type passes 25 methods and the wire (read from `Client`'s MRO, `_protocol._methods`) is unchanged: `_TreeReads` (`node`, `nodes`, `walk`, `children`, `image`) and `_CommandCalls` (`commands`, `run`, `options`, `configure`, `complete`, `models`, `parse_line`, `complete_line`); `LocalClient` follows with `_LocalTreeReads` and `_LocalCommandCalls`, and `Calls` keeps no command-line call: they go to `Commands` (`Calls.commands`). `id` is stable across reconnects (`john@laptop:tui`); a connection is not a client.
Every argument and event is a plain frozen value; over the wire (D21) the core's `Node`, `Body`,
`Author`, `Item`, `ItemData` and `Ending` travel in the log's own JSON encoding (see *wire
coding*) and the rest as their type hints say. `LocalClient` is the
in-process implementation: creating one connects, taking the snapshot and subscribing in one
synchronous act on the loop. A client is **connected** while it has a stream open; `close()`,
a cut-off, or dropping the `LocalClient` (the hub holds streams weakly) disconnects it. Every
call raises `ConnectionError` once the driver has failed (its message the failure's `"Type: msg"`,
chained) or stopped ("the driver is stopped"), or once the client was closed or cut off (a client is
its connection). A stream that ends in error raises
`ConnectionError`: **CutOff**, or one whose message is the `"Type: msg"` of the failure that ended
the driver, chained to it; after a plain stop the stream ends cleanly, and a client connecting
after either gets a stream already ended. A frontend's one rule is `except ConnectionError`,
then reconnect: a new client with the same id, since the log is the truth and there is no
resume. Its constructor is the driver's: `LocalClient` takes a private `Calls`, which holds the
driver's side of each call (`_calls.py`) so `Driver`'s public surface is `start`, `stop`, `rest`,
`use_catalog`, `reload`, `state`, `client` and `add_item`. `LocalClient` also has `take()`: the
events its stream holds now, removed, without waiting (a server writes a client's events as
batches, and sends each response after the events its call caused).

### parse_line, complete_line, nodes
`Client.parse_line(cursor, line) -> Parsed`, `Client.complete_line(cursor, line) -> list[str]`,
`Client.nodes(start, limit) -> list[Node]` · D21 §7 · new

The three calls that let a remote frontend need no copy of the driver's forms. `parse_line` is
`commandline.parse` of a line with the driver's command forms and the options forms `cursor` sees
(`/config <extension>`): a `Parsed` (the command's form, its arguments as decoded JSON, the
required parameters still missing, and for `/config` the extension and `--save`), `UnknownCommand`
for a name no command has (send the line as text), `ValueError` for a line that cannot be read.
`complete_line` is `commandline.completions` on the driver, in one call instead of one per form,
option and named type. `nodes` reads up to `limit` nodes from id `start` in id order, none past the
end (ids are dense and a node never changes): a tree view reads in ranges, not a `children` call
per node; a negative `start` or `limit` is a `ValueError`. `commandline` stays the pure library.

### PROTOCOL, ProtocolError, ProtocolMismatch
`tau.PROTOCOL`, `tau.ProtocolError`, `tau.ProtocolMismatch` (`_protocol.py`) · D21 §3, §8 · new

`PROTOCOL` is the wire's version, an integer (1 in 0.16; 2 from 0.17, for `Outcome.Ok`'s images,
D30 §8; 3 from 0.18, for a user's images: the `User` and `Input` shapes, `images` on `input` and
`send`, and the call `image`, D31; and D32's completion items, a `Notice`'s `cursor`, `extension`
and `level`, the event `Commands`, and the call `models`; 4 from 0.19, for D39: `Config.data`
may be null, an *unset* config, and a new session's root is one; `CursorView.reference`; the call
`set_reference`). By D12 a version marks a *released*
protocol: it goes up by one at a release whose `docs/protocol.schema.json` differs from the last
tag's, never per commit. `ProtocolError` (a `RuntimeError`, not a `ConnectionError`: connecting
again would not help) is the other end breaking the protocol: a message that is not JSON-RPC, a
method that does not exist, a value that does not fit. `ProtocolMismatch` (a `ProtocolError`;
`.server` is the protocol the server speaks) is `hello` naming another protocol; the reconnect
rule `except ConnectionError` does not loop on it.

### wire coding, error code
`tau._protocol` (private; `docs/protocol.schema.json`) · D21 §4, §5, §8 · new

What a server and a client both call, so neither describes a value or an error twice. **Wire
coding**: `encode(value)` and `decode(type hint, data)` turn the values of `Client`'s calls and
events to JSON and back, rebuilding the same frozen values (a remote event equals the local one). A
dataclass is an object of its fields; an event, and a `Live`'s delta, also carries `kind`, its
class name; the core's `Node`, `Body`, `Author`, `Item`, `ItemData` and `Ending` are the log's own
serde JSON, from `tau._core.wire_encode` and `wire_decode`, so there is one encoding of a node in
the system and a change to the log's encoding is a change to the wire. Serde tags a variant
externally (`{"User": "hi"}`) where events are tagged by `kind`: two styles in one schema. A value
passed to `answer`, `run` or `configure` must be JSON. **Error code**: the table `ERRORS` maps
each exception to a code by the first class in its MRO the table names (`Internal`, -32603, for
none), and a code to the class a remote client raises, so `except NoSuchCursor` catches
`CursorClosed` remotely as it does locally. **The schema** (`schema_text()`) is JSON Schema
2020-12 generated from `Client`'s signatures, the event dataclasses, the table and the core values'
`schemars` derives (tau-core's optional `schema` feature, which only tau-py turns on); it is checked
in and compared by `scripts/schema.py --check`, so any wire change is a readable diff.

### tau serve, wire, serve record
`tau serve` (`cli.py`, `_serve_cli.py`), `$TAU_HOME/serve/` (`_serve_record.py`) · D21 §1-3, §9 · new

**tau serve** serves exactly one session (the one the shared start opens, in its working
directory) on a Unix socket and on an HTTP edge (D29; both by default, `--no-unix` and `--no-http`
turn one off); **the wire** is the `Client` contract as JSON-RPC 2.0 over WebSocket on that
socket, one message per text message (not `providers._wire`), and the same messages on the edge.
The server is the private `tau._serve`; `tau.Server` (`Server.start(driver, path=None, *, session,
cwd, idle=None, http=None)`, `url`, `token`, `wait`, `close`; nothing else is public) is what serves a running `Driver`, for `tau serve` (through the private `serve_session`, the one writer of the serve record), `Started.serve` and the Harness's remote mode.
`tau serve [session flags] [-e ...] [--socket PATH]` runs in the foreground until SIGTERM or
SIGINT (the socket goes first, then the driver stops and each stream gets `end`, then the lease is released and last the record goes, exit 0) or the driver
fails (exit 1). `-d [--json]` starts it detached (its output in `<id>.log`) and prints the record
once a `hello` answers; a server already serving the session is printed with `"started": false`,
a record whose socket does not answer is stale and replaced, and two `-d` at once race for the lease
(the loser prints the winner's record). `-d` waits for events, never a length of time: the record
answering, or its child exiting. A server (foreground, or the child of `-d`) writes its
**starting mark** `<session id>.starting` (`{"pid"}`, written atomically; `write_mark`,
`remove_mark`, `starting` in `_serve_record.py`; the shared start calls it through
`start_session_on_lease`, the private form of `start_session`) as soon as it holds the session's
lease, before its config and extensions load, and removes it once its record is written. A `-d`
whose child failed `Leased` waits on while the mark is there, its pid lives and the session's
lease is held (`is_leased`), so it prints the record of a server that is starting; a session held
by a process that is not a server fails with the `Leased` error at once. A mark that fails that
test (its server died) is removed where found, if it is still the same file. A detached server exits after 10 minutes with no client
connected and every cursor at rest (a cursor with an open question is not at rest). `--stop`
asks the recorded pid to stop once it answers `hello` (`POST /shutdown` on its edge, D29 §10;
SIGTERM to a server with no edge) and waits for the record to go or its process to exit, with no
bound (after `NOTICE_SECONDS`, 3, it says once on stderr what it waits for and how to force it). The
server, on SIGTERM or SIGINT, first aborts every cursor and waits (3 seconds at most) for each to
rest, so an agent's tool is cancelled and closes the agent's cursor, as an interrupted `-p` does;
then the server closes as above;
`--schema` prints `schema_text()`. `--json` prints one JSON object per line: the record, an error
`{"error": {"type", "message"}}`, `--stop`'s `{session, pid, stopped}`. The **serve record**
`<session id>.json` (mode 600, written atomically) is `{pid, session, cwd, protocol, version, since,
log}`, plus `socket` when the socket is on and the HTTP edge's `url`, `host`, `port` and `token`
when the edge is, and the session's `name` if it had one at start (`since` in milliseconds; the
`-d` output adds `started`, and `"breakaway": false` on Windows when the starter's job kept the server in it, D29 §10); a record found at start is stale and removed. A detached server's log
is removed when it exits cleanly and kept when its driver failed; the serve directory is mode 700,
refused if another user owns it or can write it (on Windows, checked by its access list with
`_core.private_dir`). The socket has no token; the edge's token is in
the record. A served session must be kept
(`--no-session` has no id to name its files). `python -m tau` is the `tau` command.

### RemoteClient, hello, Welcome, end
`tau.RemoteClient`, `tau.Welcome` (`_remote.py`, `_protocol.py`) · D21 §3, §9 · new

`await RemoteClient.connect(socket, client, *, buffer=256)` dials the Unix socket
(`RemoteClient.connect_http(url, token, client, *, buffer=256)` the HTTP edge, D29), says **hello**
(`{protocol, client, buffer?}`; a different protocol is `ProtocolMismatch`, a `RuntimeError`, and
the connection closes) and returns a `Client` held to the protocol by the type checker; its
`welcome` is the **Welcome** the server answered: `{protocol, version, session, cwd, pid}`. Calls
are concurrent, matched by id; the events arrive as notifications into a `Feed`. **end** is the
last message, a notification whose params are `{"error": null}` when the driver stopped, or an
error object (`CutOff`; `Stopped` with the failure's `"Type: msg"`); the stream then ends, raises
`CutOff`, or raises `ConnectionError`, as a local stream does, and so does a connection that
drops without an `end`. Every call on an ended client raises `ConnectionError`. `close()`
disconnects; there is no `close` message.

### HTTP edge, HttpEdge
`tau.HttpEdge` (`_http_edge.py`), `tau._remote_http` · D29 · new

The **HTTP edge** is `tau serve`'s second transport: the wire's messages over HTTP/1.1, one
**stream** per connection (`GET /stream`, an SSE response carrying every response, `event` and
`end`) and one POST per request (`POST /stream/<connection id>`, answered `202`, or `404` with a
JSON-RPC error for a stream that is not open). Every request carries `Authorization: Bearer
<token>` (`401` otherwise); one with an `Origin` header is refused (`403`) unless allowed. Built on
asyncio streams and `h11`. **HttpEdge** is where and how a `Server` listens on it: `host`
(loopback unless `allow_network`), `port` (`None`: 3393, else any free one; `0`: any; N: N or
fail), `token` (`None`: a fresh one), `origins`, `heartbeat`, `web_root`, `web` (`False`: serve no web client). Not a frontend and not a provider:
the server's side of a transport. **`POST /shutdown`** (with the token) asks the server to stop as
SIGTERM does: `202`, or `404` from a server that its program stops (D29 §10).

### stream, connection id
`tau._http_edge.Stream` (private) · D29 · new

A **stream** is one SSE response of the HTTP edge and the client behind it: what a WebSocket is on
the socket, one `LocalClient` from its `hello` to its end. Its first event (`event: connection`)
carries its **connection id**, a random string the client's POSTs name. An id is never reused, and
a second stream may not claim one (`409`): there is no resume, a reconnect is a new stream and a
new `hello`.

### heartbeat
`HttpEdge.heartbeat` · D29 · new

The comment `: ping` a stream writes every 15 seconds, so proxies keep it open and a client that
vanished is found by a write that fails (on Linux within two heartbeats, by `TCP_USER_TIMEOUT`).
A failed write is a disconnect: the stream's client closes and its questions go to the pool.

### paste URL
`tau serve`'s banner (`_serve_cli.py`) · D29 · new

`<url>#token=<token>`: the edge's URL with its token in the fragment (which a browser does not send
to a server), printed as a second banner line only to a terminal and only without `--quiet`:
`open: …` when the edge serves a web client (the default), which reads the token from its own
address, and `for a web client: …` when it serves only a page (`--no-web`, or a broken install).

### web client, web root, tau_web, help page, own origin
`tau._web_client` (private), `HttpEdge.web_root`, `HttpEdge.web`, `tau serve --web-root`, `tau serve --no-web` · D29 §9 · new

The **web client** is a browser frontend's built files, which the HTTP edge serves without a
token on every `GET` that is not the wire (a path with no extension gets `index.html`; nothing
outside the root). Its **web root** is `--web-root DIR`, else the `dist/` of the installed package
**`tau_web`** (the wheel `ffwf-tau-web`, built from tau-code, which `ffwf-tau` depends on, so a plain
`tau serve` serves it). With `--no-web` (`HttpEdge(web=False)`) there is no root, and `/` is a short
page saying the server was started with `--no-web` and speaks only the wire at `/stream`. If
`tau_web` is missing (a broken install), the server starts, warns on stderr, and `/` is the
**help page**: a static page saying what the URL is, why its `#token=` never reached the server,
that the install is broken, and how to fix it (reinstall, or `--web-root`), with nothing of the
session in it. The edge's **own origin** (`http://<host>:<port>`; on loopback both `127.0.0.1` and
`localhost`) may call the wire, so the client it served can; any other origin needs
`--allow-origin`.

### `.tcp` file (not built)
the serve record · D29 · not built

The per-session `$TAU_HOME/serve/<session id>.tcp` that was planned to hold the edge's URL and
token. The serve record already sat beside the socket, private and written atomically, so its
fields went there instead (see tau serve, serve record). There is no `.tcp` file.

### Calls
`tau._calls.Calls`, `frontend` (private) · D16 · new

The driver's side of each call of the `Client` protocol: it holds the session, hub, questions and
commands, and implements `connect`, `watch`, `input`, `send`, `step`, `go_to`, `abort`,
`set_auto`, `open`, `add_item`, `set_label`, `remove_label`, `answer`, `forms`, `run`, `configure`,
`options` and `complete`, and `close_cursor` and `reopen` (D17). `LocalClient` calls it; the calls are documented once, on `Client`.
`frontend(check, hub, poke)` is the wrapper a call that changes the session runs in: check the
driver is running, change, publish what changed, wake the pump. It exists so that `Driver` has no
call a frontend makes.

### event
`tau.Event` (`_events.py`) · D15, D16 · retires `AgentEvent`, `WireEvent`, status

What a client hears: `Live | CursorView | CursorGone | Labels | Appended | Notice`. Small state
is sent whole whenever it changes, to every client, for every cursor; `Live` goes to clients
watching the cursor and `Notice` to one client. Observers cannot change anything. One ordered
stream per client: a change's `Appended` comes before the `CursorView` that points at its
nodes, and a `CursorView` or `Labels` that replaces an earlier copy removes it
and goes to the end. A stream opens with a `CursorView` per open cursor, a `CursorGone` per closed one, and `Labels`; the nodes are
not in it (a node never changes, so a client reads the ones it needs by id with `walk`, and
ignores an `Appended` node it has already read). Events are compared by value; a `CursorView`
holds schemas (dicts), so it is not hashable. What an extension shows (`cursor.show`) rides in the `CursorView`.

### CursorView
`tau.CursorView(cursor, at, busy, auto, questions, items, ending, hook_error, model, shown, reference)`
(`_events.py`) · D16 · new (the event D16 calls `CursorState`; that name is the read type of
`Session.cursor`)

One cursor as a client sees it, whole: `at`, `busy`, `auto`, its open `questions`
(`OpenQuestion`, oldest first), its pending `items` (whole), how its last step ended (`ending`,
an `Ending`) and the `hook_error` (`HookFailure`) of a cursor hook that failed in it. The two
are `None` from the start of a step until it ends, and after a reload: core keeps neither,
the driver notes them from the `post_step` job and the failure. Not in the tree and not
replayed, but in every snapshot, so a late client sees why a step stopped. `model` is the
qualified name of the model the cursor's branch is on (the last one a `Config` on the walk to
`at` names: what its next sample uses), read from the options' fold of that walk, so it costs
nothing per event; `None` if no `Config` on the walk names one or one is unreadable (a sample
fails with why; the view never raises). `shown` is what each extension shows on the cursor
(see **show**), as `(extension, text)` pairs in extension-name order. `reference` is the node the
cursor's reference is set to, `None` if it has none (D39, proposed); a change of it is a new view.

### show
`Cursor.show(text)`; `CursorView.shown`; `Hub.show` · Phase 5 stage D · new

**show** is one line of text per extension per cursor that every client is sent, for what the
person cannot otherwise see of an extension's state: plan mode's mode, a loop's iteration, a
search's round. `cursor.show(text)` (on a cursor handle, so from a cursor hook or a command that
takes a `Cursor`; a retired handle raises `NotInHook`) sets this extension's line on the handle's
own cursor and replaces what it showed; `cursor.show(None)` shows nothing. `TypeError` for
anything else. It is the driver's memory, like a step's ending: not in the log or the
scratchpad, so it is gone when the session is reloaded (a hook shows it again), and it is
dropped when the cursor closes (`reopen` starts with none) and when a `reload` removes the
extension. From a sync command's worker thread the write hops onto the loop and waits for it, as
`abort` does, so the hub is only ever written there. Each change is sent whole, as a
`CursorView`, which a client that has not read the last one never sees (the stream keeps one
`CursorView` per cursor): `show` is state, not a message; use `tell` for a message. A line client
prints a change as `[extension: text]` and a removal as `[extension: cleared]`. A tool hook's
handle has no `show` yet.

### HookFailure
`tau.HookFailure(extension, point, error)` (`_events.py`) · D16 · new, retires `HookError`

A cursor hook of `extension` raised, or broke its contract, at hook `point`; `error` is
`"Type: msg"`, the text a `post_step` hook sees as `Ending.Failed`. Never for a tool hook (that
is the `Err` in `Results`).

### Labels
`tau.Labels(labels)` (`_events.py`) · D16 · new

Every label and its cursor, `((label, cursor), ...)` in label order.

### Appended
`tau.Appended(nodes)` (`_events.py`) · D16 · new, retires `Saved`

Nodes added to the tree, in id order, bodies included. A client drops a call's `ToolProgress`
layer when the `Results` node answering it arrives, and a cursor's reply layer (text, thinking
and call deltas) when its `CursorView` has a different `at` or is not busy. A call answered
before its batch is whole adds no node, so nothing is sent.

### Notice, NoticeLevel
`tau.Notice(text, cursor=None, extension=None, level="info")`, `tau.NoticeLevel` (`_events.py`) · D16, D32 §2 · new

A message for one client, or for every client: a handle's `tell` (without `to`: all), a
command's progress, an input a hook refused, a spawned task's failure. Sent only to the clients
with that id; dropped if there is none connected. `cursor` is the cursor it is about (`None`: the
session), `extension` the extension that said it (`None`: τ itself), both filled in from the
handle and never by the caller, so one extension cannot speak as another. `level`
(`NoticeLevel`): `info` (for the record), `warning` (the session went on, but not quite as asked,
or it costs), `error` (what a client asked for was not done, or an extension's work failed); any
other is a `ValueError` at the `tell`.

### Commands (the event)
`tau.Commands(forms)` (`_events.py`) · D32 §3 · new

Every command's form, and `config`'s when some extension has options: what `Client.commands()`
returns at that moment, sent whole. A state event: first in a stream's snapshot (before the
`CursorView`s), and in a sync after `Labels` and before the notices, whenever the forms or the
options types change (an extension's start, a reload, a skill rescan, `TreeHandle.reassemble`);
the hub compares only when the commands or options were assembled again (their `generation`). A
`Feed` keeps only the latest unsent copy, and it never counts toward `CutOff`. It also tells a
client that the options forms it holds may be stale, and so may its `models()`: it is sent too
when `Driver.use_catalog` changed what `models()` answers (D32 §8; the hub compares
`listed_from(catalog, options)`, and the catalog itself is part of the generation). The private
driver class that holds the commands is `CommandTable`.

### CutOff
`tau.CutOff` (`_events.py`; a `ConnectionError`) · D16 · new

What a client's stream ends with when its `Appended` and `Notice` backlog passed its buffer.
Nothing buffered is delivered. The client is disconnected; it reconnects to a fresh snapshot.

### watch
`Client.watch(cursors)` · D16 · new

Choose which cursors' `Live` the client hears: exactly `cursors`, replacing the last call
(`NoSuchCursor` for one that is not open). For each cursor newly watched the stream starts with a
catch-up taken in the same act: the parts of the sample in flight that are not in the tree
yet (as `TextDelta`, `ThinkingDelta`, and `CallNamed` with `CallArgs`, calls numbered in
order) and the text of the open part (`SampleRun.catch_up`). Tool progress has no catch-up;
the result arrives as `Appended`.

### hub, Feed
`tau._hub.Hub`, `Feed` · D16 · new (private)

The driver's clients. `Hub.sync` is the one place state events are made: it compares the
session, the driver's questions, and the steps' endings with what it last published and sends
the difference (new nodes, then each changed `CursorView`, then a `CursorGone` for each cursor closed since,
then `Labels`, then notices). The
driver calls it after each client call, each pump pass, each handle write, and each question
opened or closed. `Hub.connect` publishes what is pending, then builds the snapshot from what
was published, so subscribing and the snapshot are one act. A **Feed** is one client's stream:
its buffer holds at most `buffer` `Live` and `buffer` of `Appended` and `Notice`, plus one state
event per cursor (its `CursorView`, or the `CursorGone` that replaces it) and one `Labels`; a `Live` that finds its share full is dropped, and with it the rest of its
cursor's reply in flight (until a `CursorView` of the cursor has another `at` or is not busy, or
the cursor is watched afresh): a client hears a prefix of each reply, never one with a hole,
and an `Appended` or `Notice` that finds its share full cuts the client off. One consumer: a
second concurrent `anext` raises `RuntimeError`. `take()` removes and returns what it holds. A
`RemoteClient` keeps its events in a Feed too, so a remote client that falls behind is cut off as a
local one is.

### Delta, TextDelta, ThinkingDelta, CallNamed, CallArgs
`tau.TextDelta`, `ThinkingDelta`, `CallNamed`, `CallArgs` and `Delta` (`_events.py`) · D15 · new

What a provider's `sample` yields while a part is still arriving, with no cursor
(the provider does not know it): `TextDelta(text)`, `ThinkingDelta(text)`,
`CallNamed(index, id, tool)` (a call begins forming), `CallArgs(index, text)` (more
of its `args_raw`). `Delta` is their union, with `Retrying`: what a provider may yield. Never saved.

### RetryProvider, Retrying
`tau.RetryProvider` (`_retry.py`), `tau.Retrying` (`_events.py`) · D24 section 4 · new (8E-1)

`RetryProvider(inner, *, sleep=asyncio.sleep)` is a `Provider` that holds another one (its
`name`, `check` and `aclose` are the inner's) and tries a failed sample again: only while the
inner provider has yielded no part or delta, on HTTP 408, 429, 502, 503, 504 and 529, a 500 that
carries `Retry-After`, and a failure whose `__cause__` is an `httpx.TransportError`; never on
`ProviderClosed`, a failure with no status and no transport cause, or a plain 500. At most 3
retries, each after the server's `Retry-After` if it gave one (over 60 s fails the sample at once,
naming the wait), else 1, 2 and 4 s. The policy has no options. `start_session` wraps every
provider in it unless `load` has `retry: false` (`tau ext disable retry`); `retry` is a `load`
key and a row of `tau ext list`, but no extension. Before each wait it yields
`Retrying(attempt, attempts, seconds, reason)`: a `Delta` that is no part of the reply, does not
count as output for the "nothing yielded" rule, and is forwarded as a `Live`; a client that starts
watching during the wait is told it with the seconds left (none once the wait is over). The wait is part of the sample, so an abort ends it.

### tool progress, ToolProgress
`tau.ToolProgress(node, call_id, text)` (`_events.py`) · D15 · new

What a running tool shows through its progress callback: `text` is the output that arrived
since the previous `ToolProgress` of the same call, not the whole so far. The call is `node`
(the batch's node, the `Assistant` node holding the call) and `call_id`: servers may reuse ids
across batches, so the id alone is ambiguous. Not a `Delta`: a provider cannot yield one. The
driver wraps it as `Live(cursor, ToolProgress(...))` while the call runs. Never saved: `Results`
holds only the `Outcome` the tool returns. Obeys the buffer rules of any `Live` (a full
buffer drops it).

### LiveDelta
`tau.LiveDelta` (`_events.py`) · D15 · new

`Delta | ToolProgress`: what a `Live` carries. A provider's `sample` yields only `Delta`.

### progress callback, Progress
`tau.Progress` = `Callable[[str], None]` (`_protocols.py`) · D15 · new

What a tool is given to show partial output: `progress(text)`. A hand-written `Tool` opts in by
giving `call` a parameter named `progress`, detected once when the driver is built
(`tool_keywords`, once, in `check_tools`); a `progress` that cannot be passed by keyword
is a `DefinitionError`. A `call_id` parameter gets the call's id in the same way (see
**call_id keyword**).
Callable from any thread. After the call is over (returned, aborted, cancelled) it does
nothing and raises nothing; empty text is dropped; a non-`str` raises `TypeError`. A described
function takes it as a parameter annotated `Progress`, whatever its name, an **injected
parameter** that is not one of the tool's `parameters`; a parameter named `progress` with another
annotation is an ordinary argument.
`bash` calls it with its output, at most once per 100 ms; the command never waits on it, the
answer waits for a call already running and the final flush.

### live event, Live
`tau.Live(cursor, delta)` · D15, D16 · new (the ADR's first draft said "draft event")

A `LiveDelta` on the cursor whose sample (or tool call, for `ToolProgress`) produced it. Never
in the tree. Heard only by clients watching the cursor (**watch**); a client whose share of the
buffer is full loses it, and the rest of that reply, with no mark: live events are advisory, and
what is heard of a reply is a prefix of it. Client rules: a `CallArgs` whose `CallNamed` you never
saw is a broken stream, to be said and not drawn; draw the stream as a layer over the cursor and drop it
when the cursor's `CursorView` has another `at` or is not busy; drop a call's `ToolProgress`
layer, keyed by `(node, call_id)`, when a `Results` node of that batch answering the call arrives
in an `Appended`.

### driver
Python `tau.Driver` · new

Performs jobs and answers each with its result and the time. Decides nothing. The only
place that awaits. `Driver(session, providers, catalog, *, tools, extensions, clock, user_config)`:
built from a session, a mapping of provider name to provider (each keyed by its own
`name`, else `ValueError`; a sample whose model names another provider fails with the
known names in the `sample_error`), a `ModelCatalog` (where it resolves the model name in
`config_at(at)` at each sample), tools, extensions, and a clock. `use_catalog(catalog)`
replaces the catalog for samples dispatched after it (a frontend that reloads the config
files calls it); a sample already running keeps the model it resolved. `reload(extensions)`
runs other extensions in place of the driver's (the driver's own `tools` stay) from the next job
it dispatches: it rebuilds the options, the tools and their owners, and the commands, and forgets
every folded `Config`, all or nothing (`DefinitionError`, nothing changed, as at construction). It
is refused with `Busy`, naming the cursors, while any cursor is busy or any effect is out (a
command waiting for its step has no effect out, but its cursor is busy), because every job holds
the set it was dispatched with (a tool call is an effect, so a tool cannot reload the driver it
runs in); a failed or stopped driver raises as every call does. The tree is not
rewritten: a `Config` node that sets options of an extension no longer there, or that no longer
fit its options type, fails when read (`ConfigError` from `options()`), not at the reload. What the
removed extensions showed (`show`) is dropped, and the clients are sent the views without it. Apart
from that, like `use_catalog` it tells no client anything: a client asks `commands()` and `options()` again, so
what those return changes from the call after the reload. Its public surface is
`start`, `stop`, `rest`, `use_catalog`, `reload`, `state`, `client(id)` (how a frontend gets a
`LocalClient`) and `add_item`; the calls a client makes are implemented by a private `Calls`
(`_calls.py`), documented on `Client`: they run on the loop thread, call the session, publish what
changed (`Hub.sync`), then poke the pump. `add_item(to, data)` is for whoever has something to
tell a resting cursor from outside a hook (a timer extension, `tau serve` relaying a webhook): any
`ItemData` but `Input`, which only `input` and `send` add (they say who wrote it).
Once the driver has failed or stopped, every client call raises `ConnectionError` (the failure's
`"Type: msg"`, chained, or "the driver is stopped"), and a stream connected then ends at once
(with the failure, or cleanly after a plain stop).
Extensions are a list given to the constructor, in hook order, checked there
(**check_extensions**); how `config_at` will name them is open.
`stop()` ends the clients' streams. A failure of the pump or an effect cancels the effects
still running, ends the streams with it, and makes `rest` raise `ConnectionError` chained to it;
after `stop()`, `rest` raises `ConnectionError("the driver is stopped")`, also for a caller already
waiting. A hook adds its extension's item through
its handle. `state()` is the one read a harness needs (**DriverState**).

### pump
`Driver._pump` · new

The one coroutine per session that calls `next_job` and `answer` (D11 rejects a
task per cursor). Loop: for each cursor with no effect out that is busy,
take its next job and start it as a unit; then await the queue and
answer with what arrives. `next_job` is not idempotent, so it is never called while a
cursor has an effect out, except after a `CallDone` (expecting `Pending`).

### unit
`Driver` (`DriverState.units`) · new

One task performing one effect: a hooks job, a sample, or one call of a batch.
It reports `(cursor, Answer)` to the pump's queue when done.
A cancelled unit reports nothing.

### DriverState
`tau.DriverState` (`_driver.py`), from `Driver.state()` · new

A frozen snapshot for a harness telling quiet from busy: `units` (effects running),
`queued` (the pump has a report or poke to take, or a busy cursor with no effect out),
`open_questions`, `parked` (effects parked in the driver: one with a question open, or a handle's
`rest` or `close_cursor` out, waits for an answer or another cursor, and counts once however
many of those it has out, so a harness counts it beside a held gate), and `failure` (what the pump or an effect died of, else `None`). Replaces the separate reads and `Driver.check`; reading it
needs the session open.

### poke
`Driver._poke` · new

A **poke** wakes the pump after a frontend call.

### Subject
`tau.Subject` · new

The mutable holder a cursor hook receives: `draft` (`pre_input`,
`pre_sample`, `pre_reply`), `node` (`post_reply`, `post_result`), `ending`
(`post_step`). The hook's edits to `draft` are what the hook answers with.

`tools` is for `pre_sample` alone: the names of the tools the sample about to be asked is
offered, or `None` (every hook starts with it) for all of them. What the hooks leave there when
the point is done is the offer; the sample is given the driver's tools of those names, in the
driver's order, and the next sample starts at `None` again. `[]` offers none. A name that is not
one of the driver's tools (extensions' included) fails the step as a hook that breaks its
contract does, `ValueError` naming the unknown names and the tools there are; so does a `str`
(`TypeError`) or `tools` set at any other point (`ValueError`: nothing else uses it). An offer is
not a wall: a model may call a tool it was not offered, and the call runs unless a `pre_tool`
hook refuses it. An extension reads the driver's tool names with `Cursor.tools()` (any handle's `tools()`), and offers
those of its own choosing that are among them (plan mode's `read`, `grep`, `bash`); naming one the
driver lacks fails the step. Every `pre_sample` answer replaces the last offer: the next sample
starts at `None` again, also after a step that was halted, answered by a draft, aborted or closed.

### CallDraft
`tau.CallDraft` (`_protocols.py`) · new

The call draft a tool hook receives: `{id, tool, args_raw, outcome?, reach}`. `reach` (D35 §1,
proposed) is the *reach* of the code that made the call, `None` when not known or not narrowed: every tool. `id`, `tool` and
`reach` are read-only (an edit would be ignored, so setting one raises `AttributeError`); `args_raw` and
`outcome` may be set. Setting `outcome` in `pre_tool` answers the call (later `pre_tool`
hooks still run); in `pre_result` it edits the outcome. The hook that changed the outcome is
its `by`.

### SampleError
`tau.SampleError` · new

What a provider raises to fail a sample. Parts it yielded first are kept: the
reply is committed with `stop: Error` and the error's `meta`. The driver
answers `Sampled { parts, end: Failed { error, meta } }`; core decides which. Any other
exception from a provider fails that one sample (D15); an invariant break in the driver
stops it, surfacing through `DriverState.failure` and the event streams.

`SampleError(message, meta, *, status=None, retry_after=None)`. `status` is the HTTP status
of an error response (`None` when there was no response); `retry_after` is the seconds the
server asked to wait (`None` if it did not say). A retrying wrapper provider reads both
(D15); nothing in core or the driver does.

### ProviderClosed
`tau.ProviderClosed` (a `SampleError`; `_protocols.py`) · D15 · new

What a sample raises when its provider was closed (`aclose()`) before it started, or while
it ran. Not transient: a retry cannot succeed, so a retrying wrapper provider passes it on
instead of retrying as it would a connection error.

### rest
`Driver.rest(cursor)` · new

Await until the cursor is at rest: not busy, no effect out.
Raises `ConnectionError` once the driver has failed or stopped (the failure chained). A cursor held by an open
question or a gate does not rest. The pump wakes its waiters after each pass.

### Clock, SystemClock
`tau.Clock`, `tau.SystemClock` · new

`now() -> int` (milliseconds). The driver reads time only through it, so tests
move time themselves.

### record
*spike* `tree::Record` · new

What must be made durable, in order, queued in `Session::outbox`:
`Write { node, mv }` (a node and its move, one record), `Move`, `Label`,
`Reference { cursor, node }` (set a cursor's reference; no node clears it; D39, store version 4),
`Close { cursor }` (a cursor is closed; see **close (a cursor)**; additive, so `VERSION` is unchanged),
or `Sync { pad }` (a sync point; `pad` is the scratchpad as it stands there,
if it changed since the last sync, for the store's scratchpad file — never
written to the log).
Queued in the **outbox** (`Session::outbox`) until the store writes them.

### sync point
*spike* `Session::sync`, `Session::synced`, `Record::Sync` · new

Where queued records must reach disk: before each post hook and when a step
ends (`post_reply`, `post_result`, `post_step`, then rest or restart). A
phase's writes, its pre hooks' included, share one sync. `synced()` is true
when nothing changed since the last `Sync`.

### store
`tau_store::Store` · retires session store, `SessionCatalog`

The only Rust code that touches the filesystem: one session per directory,
holding the **log** (`log`, append-only records) and the **scratchpad file**
(`scratchpad`, rewritten by rename) (D12). Each file starts with a magic and
a version (`VERSION`); a record on disk is its length, a CRC-32, and the
record as JSON. `Store::create(dir, session)` writes a new session whole and
links it into place; `Store::open(dir)` takes the lease and loads;
`Store::save(session)` takes the outbox, writing and syncing the log at each
`Sync`, then the scratchpad file. Its errors (`tau_store::Error`): `Io`,
`Leased`, `Exists`, `NotASession`, `Version` (a file outside the versions this build reads:
`VERSION` is 4 since D39, `USER_IMAGES` 3 (D31) and `BASE` 2 (D30), and 1 is read too. A file
is written as the oldest version that reads every record it holds: `BASE` until it holds a
record only 3 reads (a `User` node with images; a scratchpad with an input that has images),
then 3, and 4 once the log holds a `Reference` record (a scratchpad is never past 3): the lease
holder rewrites a log's header to `BASE` just before its first append and to the newer version
just before the first such record, and a new session starts at `BASE`, so a 0.17 build still
opens a session that never held a user image, and an older 0.18 one a session that never held
a reference; a v1 session opened without a write, or one that fails to load, stays v1), `MissingImage` (an image a record names that is neither carried nor in the
image directory), `Corrupt` (a damaged
scratchpad file), `Undecodable` (an intact log record that does not decode),
`Core` (the log does not replay), `TooLarge` (a record of 4 GiB or more, refused
while encoding: nothing of that `save` is written, and the session closes as
after any failed save). `save` consumes the
store and returns it on success: after an `Io` error it is gone with its
lease, as after a crash, and the session is opened again. **JMFTS** (Phase 7) is a replica of the log,
never the store of record.

### TooLarge
`tau.TooLarge` (`tau_store::Error::TooLarge`, a `ValueError`) · new

A record whose encoding does not fit the log's `u32` length (4 GiB or more).
It was a panic that poisoned the session; it is an ordinary failed save now.
The record is refused before anything of that save reaches the log, so the
session closes and reloads as last synced.

### torn tail, dropped
*spike* `Store::dropped`

Whatever follows the log's last good `Sync` on open: a record cut short,
one failing its checksum, records never synced, damage. Open cuts it (so a
session goes on from its last sync) and keeps the bytes as
`dropped-<offset>` in the session directory; `dropped` is how many. Only a
record that is short or fails its checksum is torn. A record whose length and
checksum agree but whose JSON does not decode is intact, not torn: open fails
with `Undecodable` (Python `tau.Undecodable`, a `ValueError`; names the
log file, the record's position from 0, and its byte offset) and cuts nothing,
wherever in the log it is. Rust only:
the Python `Session.dropped` was removed, because nothing but a test asserting
`0` ever read it.

### lease
*spike* in `Store` · retires `SessionWriteLock`

An exclusive `flock` on the log, held while a `Store` lives. Only the holder
writes and runs steps; a second open is `Error::Leased`. `tau_store::is_leased` (Python
`tau._core.is_leased`, under `tau._sessions.is_leased`) takes it and lets it go at once, to ask.
On Windows a lock is mandatory (a locked byte cannot be read through another handle), so the
lease there is a `LockFileEx` on one byte far past any log's end, which leaves the log readable
by `Store::read` and `first_user` (`tau-store/src/lease.rs`; `Taken` is its answer).

### platforms, require_unix_sockets, proctable
`.github/workflows/publish.yml`, `tau._remote.require_unix_sockets`, `tests/proctable.py` · Phase 9 · new

τ builds and is tested on Linux (x86_64, aarch64), macOS (arm64, x86_64) and Windows (x86_64).
What is not ported says so where it is used, naming the platform, and is never imitated: on
Windows the `bash` tool (see *base tools*), `tau serve` and its clients
(`require_unix_sockets`: the wire is a Unix domain socket, which Python's asyncio does not
offer there), projects (D13: finding a `.tau/` is a `TrustError`, since the owner and
mode checks are not ported) and path patterns in permission rules (`read:GLOB` and the other path
tools: a `ValueError` where the rule is configured). `tests/proctable.py` is the process table for the tests
(`/proc` on Linux, `ps` on macOS), and a test of something Windows lacks is skipped there with
the reason.

### tokens extra, ffwf-tau-tokens, tau_tokens, lockstep
`pip install 'ffwf-tau[tokens]'`; the wheel `ffwf-tau-tokens` (`tokens/pyproject.toml`); the
package `tau_tokens` (`tokens/python/tau_tokens`, native module `tau_tokens._core`); the crates
`tau-tokens` and `tau-tokens-py` · D26 section 7.1 and 7.2 · new (T4)

The **tokens extra** installs a second wheel, **`ffwf-tau-tokens`**, imported as **`tau_tokens`**:
local tokenizers for the `tokens` extension. `tau-tokens` is the pure crate (bytes in, counts out:
no file, no connection, no clock) and `tau-tokens-py` its bindings. The wheel depends on nothing,
and the main wheel gains nothing from it: `scripts/check_tokens_wheel.py` fails when `tau-py`
depends on `tokenizers`, `tiktoken-rs` or `minijinja`, and when anything the second wheel is built
from needs a C toolchain. **Lockstep**: both wheels take the Cargo workspace's version, the extra
pins `ffwf-tau-tokens==` that version, and the same script fails when the pin is another. The
extension's own check of `tau_tokens.__version__` against `tau.__version__` is not built yet.

### Tokenizer (tau_tokens), piece, memo
`tau_tokens.Tokenizer` (`tiktoken(name)`, `from_json(data)`, `encode`, `count`, `vocab_size`,
`work`); `tau_tokens::Tokenizer` · D26 section 7.3 · new (T4)

Text in, token ids or a count out. Two kinds: an embedded OpenAI encoding (`o200k_base`,
`cl100k_base`) and a Hugging Face tokenizer made from the bytes of a `tokenizer.json`, with any
truncation and padding the file asks for turned off. Nothing is added around the text (no BOS). A
Hugging Face tokenizer finds its added and special tokens in the text, as a server does when it
encodes a rendered request; a tiktoken encoding reads them as ordinary text. `count(text)` is
always `len(encode(text))`. A **piece** is a run of text between two added tokens, after the
tokenizer's own splitting and normalizing; the tokenizer counts each piece on its own, so the
**memo** keeps each piece's count by its whole text (and whether it starts the text, which one
kind of tokenizer treats differently) and a second count of a longer conversation tokenizes only
the new pieces. `work()` is `(pieces tokenized, pieces read from the memo)`. The memo holds at
most 16 MiB of text; past that it keeps only what the newest count used.

### ChatTemplate, Now
`tau_tokens.ChatTemplate` (`ChatTemplate(source, tokens)`, `from_config(config, source)`,
`render(messages, tools, add_generation_prompt=, extra=, now=)`); `tau_tokens::ChatTemplate`,
`tau_tokens::Now` · D26 section 7.3 · new (T4)

A model's chat template: what turns a request's messages and tools into the text the model is
given. It is rendered as `transformers`' `apply_chat_template` renders it: Jinja2's whitespace
rules, loop controls, `tojson` as `json.dumps`, `raise_exception`, `strftime_now`, the named
special tokens (`bos_token`, `eos_token`, ...) as variables, `tools` and `documents` `None` when
there are none, a message's reasoning under both `reasoning_content` and `thinking`, and every
value printed as Python prints it. A `tokenizer_config.json` gives the template (or several by
name: `tool_use` is used when the request has tools, else `default`) and the tokens; a
`chat_template.jinja` or a server's own template replaces the config's. **`Now`** is the date and
time `strftime_now` prints, which the caller passes (`now=`, a `datetime`): the crate reads no
clock, and a template that reads one without it is refused. `extra` is more variables for the
template (`enable_thinking`). What the template or the engine refuses is a `TemplateError`.

### tokenizer identity
`tau_tokens.parse_identity(text)`; `tau_tokens::TokenizerId` (`Tiktoken`, `Hf`, `File`) · D26
section 7.4 · new (T4)

The string that names a tokenizer, in a model's `tokenizer` setting and in a calibration record:
`tiktoken:NAME`, `hf:OWNER/REPO` or `hf:OWNER/REPO@REVISION`, `file:/abs/tokenizer.json`. A
repository's name and a revision are letters, digits, `.`, `_` and `-` only, since they become a
directory and part of a URL. `none` (the setting that turns tokenizers off) is not an identity.
Anything else is an `IdentityError`.

### tokenizer catalogue, prior, candidate, confirmed, dropped, residual
`tau_tokens.catalogue()`, `candidates(model, n_vocab)`, `verdict(pairs)`;
`tau_tokens::CatalogueTokenizer` (`id`, `vocab`, `served`, `models`), `Pair` (`group`,
`reported`, `counted`), `Verdict`; `crates/tau-tokens/src/catalogue.json` · D26 section 7.4 · new (T4)

The **tokenizer catalogue** lists the base tokenizers a model may be counted with: each one's
identity (an embedded encoding, or a Hugging Face repository pinned to a commit), `vocab` (how
many token ids it has), `served` (other sizes a server reports for it, such as the model's own
embedding size) and `models` (patterns over a lowercased model id, `*` for any run of
characters). `candidates` ranks them for a model: only those whose size fits the server's
`n_vocab` when it reports one (its own, a served one, or its own padded to a multiple of 64 or
128), ordered by **prior**, the length of the most specific pattern that matches the model id (0:
the id says nothing). **Fingerprinting** scores a candidate by **residuals**: the tokens a server
reported for some text less the tokens the candidate counts in it, which the right tokenizer
leaves constant within a `group` (replies; a mix of roles). `verdict` is **confirmed** after
three pairs of one group with one residual, one of them of 200 tokens or more; **dropped** as soon
as two pairs of one group disagree; **candidate** otherwise. Fetching tokenizers, keeping the
verdict and telling the clients are the `tokens` extension's (D26 T6).

### TokenizerError, TemplateError, IdentityError
`tau_tokens.TokenizerError`, `TemplateError`, `IdentityError` (each a `ValueError`);
`tau_tokens::Error` (`Tokenizer`, `Template`, `Identity`) · D26 section 7 · new (T4)

What `tau_tokens` refuses, by what was wrong: bytes that are not a `tokenizer.json` or a name
that is not an embedded encoding; a template that does not parse, fails on a request, reads a
clock it was not given or refuses the request, and a request that is not the JSON a template is
given (a number too large to print as Python would is one); a string that is not a tokenizer
identity. None is a fallback for another, and none returns a count.

### tokenizer goldens, artifact, sweep
`tests/fixtures/tokens/`, `scripts/tokens_goldens.py` (`fetch`, `present`, `generate`, `sweep`),
`scripts/tokens_reference.py`; the pytest marker `tokenizers` · D26 section 10, T4 · new (T4)

The **goldens** are what the reference implementations (`transformers`, `tokenizers`, `tiktoken`,
Jinja2) print for the tests' inputs: ids and counts for every text, rendered text for every
request, kept as hashes for real models and whole for the templates written for the tests. An
**artifact** is a real model's tokenizer files, pinned to a commit and a sha256 in
`artifacts.json` and fetched into `target/tokens-files/`, never checked in; a test that reads
them is skipped (pytest) or ignored (cargo) with the fetching command as its reason, and fails
instead when `TAU_TOKENS_FILES=require`. The **sweep** compares `tau_tokens` with the references
on every Unicode code point; it is run by hand when a dependency changes. Every test under
`tests/tokens` has the marker `tokenizers` and fails to import without the wheel; `-m "not
tokenizers"` is the one way to leave them out.

## The public API

### public surface, group, made_by_tau
`docs/api/groups.toml`, `docs/api/README.md`, `scripts/api_docs.py` · Phase 7C · new

What one of three readers needs (an extension author, a frontend author, an embedder), and
nothing else. A **group** is a reader's reason to open a set of names (`extensions`, `clients`,
`events`, ...); `groups.toml` lists them, every name of `tau.__all__` is in exactly one, and a
name is `Name` (`tau.Name`) or `module.name` for the public modules `tau.cli`, `tau.commandline`
and `tau.trace`. Every other module's name starts with an underscore. **`made_by_tau`** lists the
classes tau makes and hands over (a handle, a `LocalClient`): their constructors are not part of
the surface. A public signature names only public types; `api_docs.py --check` fails otherwise.

### surface manifest, reference
`docs/api/surface.txt`, `docs/reference/` · Phase 7C · new

Both generated from the code by `scripts/api_docs.py` and compared by `check.sh`, so a change
to the API is a diff. The manifest is every public name with its signature, sorted. The
reference is one Markdown page per group, from the docstrings. A native type's docstring is its
Rust `///`; `_core.pyi` carries the same text (`scripts/stub_docs.py` copies it) and the check
holds the two equal. `scripts/ratchet.py` counts public names without a docstring.

## Testing

### Harness
`tests/behavior/harness.py`

What every behavior test drives, shaped like `tau serve`: a session in a
directory with a `Driver` over the fakes, and a client for client `term`.
`Harness.create`/`load`; the client's calls (`input`, `send`, `step`, `abort`, `go_to`,
`set_auto`, `respond`: answer the cursor's oldest open question); `connect(id)` for another
client and `view(cursor)` for a cursor as a client connecting now is told of it; `settle`;
`crash`; `dies` (wait for the driver's failure); `send_unattended` (`send` with nobody connected: the
host sends as `term` and leaves in one act);
`until` (yield until a condition holds); snapshots (`snapshot`, `bodies`, `nodes`, `notices`:
those the `term` client was sent). **Modes** (`Harness.mode`, set by an autouse fixture in
`tests/behavior/conftest.py` that runs every behavior test twice): `local`, where the clients are
`LocalClient`s of the driver, and `remote`, where the Harness serves the driver (`tau.Server`) on a
Unix socket in a short temporary directory and `client`, `connect` and `view` are
`RemoteClient`s of it. What reads the host (the session, `driver.state()`, snapshots, `add_item`,
`crash`) stays the host's. A test of something a wire cannot carry is marked
`local_only("why")` (an object dropped without `close`), and an assertion about an exception's
`__cause__` or about a step still running when a call returns is made in `local` mode only.

### settle
`Harness.settle` · new

Yield to the loop until the driver is quiet (no report or poke queued, no busy
cursor without an effect out) and every unit is **parked**, on two passes in a
row. Never sleeps and never advances the clock; re-raises what a unit died of.
Gives up with an error after 10,000 passes. In `remote` mode it then makes one round trip on each
remote client: a response arrives after the events published before it (D21 section 3), so they
are queued when it returns.

### parked
A unit waiting on something only a test releases: a held `Gate` or an open
question. `settle` compares the driver's unit
count with the parked count.

### crash
`Harness.crash` · new

Cancel every task without answering, close the session unsynced, reopen it from
disk, start a new driver on the same fakes.

### Gate
`tests/behavior/fakes.py` · new

A latch a fake waits at. `held` counts waiters; `release()` lets them and all
later arrivals through.

### FakeProvider, FakeTool, FakeClock
The only fakes allowed (rule 4): scripted samples (`Reply`, `Fail`; a `Gate` after
`gate_after` parts; each request's walk ids and resolved model recorded; `fake_catalog` and `FAKE_CONFIG` give the Harness its one model), scripted
outcomes (calls recorded), and time that moves only on `advance`.

### Transcript
`tests/providers/fixtures/`, `tests/providers/transcripts.py` · new

A real server's response recorded as raw bytes (`*.sse`, or `http_error.http`
with its status line and headers) and replayed through `httpx.MockTransport`
(`Server`, with `GatedStream` and `CutStream` for streams a test holds or
breaks). Recorded from llama.cpp serving Qwen3; never edited.

### Recorder
`tests/behavior/fakes.py` · new

Not a fake: a real extension that records the hooks it is run at (`points`,
`subjects`, `endings`) and returns the string a test gives it for a point.

## Tracing

Observability only: none of these changes what a session does, and none is
in the model. Findings are in `docs/as-built/traces/`.

### span
`tracing` crate spans in `tau-core`, `tau-store`, and `tau-py` · new

A named interval in the code, made with the `tracing` facade, which costs a
static check and nothing else while no subscriber is installed. Names are
`core.*` (the machine: `write`, `append`, `answer`, `next_job`), `store.*`
(`save`, `append`, `fsync_log`, `write_pad`, `fsync_pad`, `fsync_dir`), and
`py.*` (a `Session` method's whole body, with `py.lock`, `py.machine`, and
`py.save` inside it). `tau-core` only makes spans: it installs no subscriber
and does no IO.

### trace
`tau.trace` · new

One recording of spans, written as a Chrome trace file (Perfetto,
chrome://tracing) by `tracing-chrome`. `trace.start(path)`, `trace.stop()`,
and `trace.capture(path)` (both as a context manager). At most one runs per
process. The driver's own spans, `trace.span(kind, name)` (`hook`, `sample`,
`tool`, `driver`), are timed on the native clock and merged in by `stop`, one
track per asyncio task; they are no-ops when no trace runs.

### trace_to, stop_trace, trace_clock
`tau._core` · new

The native half of a trace: `trace_to(path)` installs the global subscriber
the first time and starts recording, `stop_trace()` returns when the file is
complete, `trace_clock()` is microseconds on the spans' own clock. Not for
callers other than `tau.trace`.

### TraceError
`tau.TraceError` (`tau._core.TraceError`, a `RuntimeError`) · new

A trace started while one runs, stopped while none runs, or that cannot be
installed because another global tracing subscriber is.

## Retired terms

| 0.15 term | replaced by |
|---|---|
| entry, side entry | node, side node |
| incomplete, finalize | nothing: nodes are written once |
| leaf, default leaf | `at` |
| head cursor, acting cursor | every cursor is explicit |
| `TurnFrame` | the `Config` on the walk |
| turn (four senses) | step (D1) |
| submission, multitask strategy | input items (D2) |
| suspension, responder | auto-step off; a question |
| lane | nothing |
| head | frontend |
| backend | provider or frontend |
| fork (in-session) | branch |
| compaction entry, splice | the compaction extension (D3) |
| `input` hook | `pre_input` |
| `before_agent_start` | `pre_sample` |
| `tool_call`, `tool_result` | `pre_tool`, `pre_result` |
| `turn_end`, `user_turn_end` | `post_reply` or `post_step` |
| `annotate`, node-written hooks | event observers |
| session write lock | lease |
| handler policy | nothing (Q9) |
| `@tool(describe={...})` | `Annotated[T, "text"]` on the parameter; no decorator, the driver describes the function (D16) |
| `Saved` | `Appended`, and the `CursorView` that points at its nodes (D16) |
| `HookError` (event) | `CursorView.hook_error`, a `HookFailure` (D16) |
| `EventStream`, `Driver.events` | the `Client`, which is its own stream (D16) |
| `Driver.questions`, `Driver.respond`, `Question` | `CursorView.questions`, `Client.answer`, `OpenQuestion` (D16) |
| `CallKey` | nothing: a `Results` node in `Appended` names the calls it answers |

Retired during design review: committed, uncommitted, boundary, cycle, base
extension, `deliver`, `combine`, returned input, run, batch states,
journal, journal item, `idempotent`, `Result`, fast-forward, claim,
`Session.rerun`, `Skipped`, refuse/handled/pass, restating `Config`, label on
the move record, `post_open`, `post_input`, interrupt, scratch, the throttle
(`THROTTLE`, `Pos::Throttle`, `Job::Wait`, `Answer::Waited`, `Clock.sleep_until`).
