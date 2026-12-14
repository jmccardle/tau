# Writing an extension

An extension adds to a session without changing τ. It is a Python object with a `name` and any
of these:

- **tools** the model can call,
- **commands** a person types as `/name`,
- **options**, settings kept in the config,
- **hooks**, functions τ calls at fixed points of a step.

It can also show a status on a cursor and ask whoever is watching a question. If you have not
read [the model in ten minutes](model.md), read it first: a *cursor*, a *step* and a *hook point*
mean something exact.

## A complete extension

This one gives the model a `shout` tool, gives you a `/count` command, has one option, and asks
for permission before any tool runs. It is a module with an object named `extensions`.

```python file=shouter.py
"""shouter: a tool, a command, an option, a hook and a status."""

from dataclasses import dataclass
from typing import Annotated, Literal

from tau import Body, CallDraft, Cursor, NodeHandle, ToolError


@dataclass(frozen=True)
class Options:
    max_chars: Annotated[int, "longest text the shout tool takes"] = 40


class Shouter:
    name = "shouter"
    options = Options

    def __init__(self) -> None:
        self.tools = (self.shout,)
        self.commands = (self.count,)

    def shout(self, text: Annotated[str, "what to say"], node: NodeHandle) -> str:
        """Return the text in capitals."""
        longest = node.options().max_chars
        if len(text) > longest:
            raise ToolError(f"say at most {longest} characters")
        return text.upper()

    async def count(self, cursor: Cursor) -> str:
        """Say how many nodes are on this branch."""
        mine = await cursor.ask("Count only the messages you sent?", bool)
        nodes = cursor.walk()
        if mine:
            nodes = [n for n in nodes if isinstance(n.body, Body.User)]
        cursor.show(f"{len(nodes)} counted")
        return f"{len(nodes)} nodes"

    async def pre_tool(self, node: NodeHandle, call: CallDraft) -> str | None:
        verdict = await node.ask(f"let the model call {call.tool}?", Literal["yes", "no"])
        return None if verdict == "yes" else "the user said no"


extensions = [Shouter()]
```

The rest of this page explains each part, then how to test the extension and how τ finds it.

## Tools

A tool is a plain function in the extension's `tools`. τ builds everything the model is told from
the function:

- the **name** is the function's name, and the **description** is its docstring. A function with
  no docstring is refused when the extension loads (`DefinitionError`).
- the **parameters** are a JSON Schema built from the type hints. Every parameter needs one.
  `Annotated[T, "text"]` adds a description the model reads. A parameter with a default is
  optional.
- the function **returns a `str`**, which becomes the call's result, or text and images (see
  [Returning an image](#returning-an-image)).

The hints may be `str`, `int`, `float`, `bool`, `Literal` of strings or integers, `list[T]`,
`T | None`, `pathlib.Path`, and the named types `Model`, `CursorId`, `LabelName` and `NodeId`
(a value that must be a configured model, an open cursor, an existing label or an existing node).
Anything else is refused when the extension loads, with a message naming the function and
parameter.

A function that fails tells the model why. Raise `ToolError("message")` and the model reads
exactly that text. Any other exception is reported as `Type: message`. A bad argument from the
model (a missing one, the wrong type) is reported the same way, without your function running.

A **sync** function runs in a worker thread, so it never blocks the session; an `async` one runs
on the loop. A few parameters are filled in by τ, found by their annotation, and hidden from the
model:

| annotation | what you get |
|---|---|
| `NodeHandle` | a handle on this call's **batch**, the tool calls one reply asked for (as `shout` uses it) |
| `TreeHandle` | a handle on the tree, with no cursor of its own |
| `Progress` | a function, `progress("text")`, that shows partial output while the tool runs |

A tool that takes a handle (`NodeHandle` or `TreeHandle`) must be listed on an extension, since
the handle is bound to it; any other tool can also be given to a driver on its own. A `Cursor` is
refused: a tool does not run on a cursor.

A function is the easy way to make a tool. An object works too, with `name`, `description`,
`parameters` (a JSON Schema) and `async call(self, args_raw)`, which gets the call's raw JSON text
and answers an `Outcome`: a tool that runs somewhere else, say, in another sandbox. Name a keyword
parameter of `call` and τ passes it, each opt-in found once when the driver is built:

- `progress`: the same `Progress` function as above.
- `call_id`: the id of the call, the `id` of the model's `Part.Call` (the `call_id` of its
  `ToolProgress`): a label, so a remote executor's logs name the call the log holds. It is not a
  key. A model's ids can repeat from one reply to the next, and two cursors can run calls with the
  same id at once, so a tool that must tell its calls apart makes its own ids.

```python skip
class Remote:
    name, description = "remote", "Run on the sandbox."
    parameters = {"type": "object", "properties": {}}

    async def call(self, args_raw: str, *, call_id: str | None = None) -> Outcome:
        job = uuid.uuid4().hex  # the sandbox's own key; call_id only labels its log line
        return Outcome.Ok(await sandbox.run(job, args_raw, label=call_id))
```

A keyword that cannot be passed by keyword (positional-only) is a `DefinitionError` when the driver
is built. A tool made from a function has no `call_id` to take.

Tool names are not namespaced, since the model and the log use them as they are. Two tools
with one name are an error.

### Returning an image

A tool may give the model an image beside its text, in the same result: return an `Image`, or a
list of `str` and `Image` (the strings are joined by newlines; the model reads the text, then the
images in order). `Image(data)` takes a PNG, JPEG, GIF or WebP file's bytes and reads its type and
size from them (`BadImage` for anything else); `Image.from_path(path)` reads the file at once, so
the image does not depend on the file staying. The session keeps the bytes beside its log, once
each, and sends them with every request that holds the result.

```python
import asyncio
import datetime
from pathlib import Path

from tau import (
    Body,
    Driver,
    Finish,
    Image,
    ImageLimits,
    Part,
    Session,
    Stop,
    SystemClock,
    model_config,
    read_models,
)

# A 1x1 PNG, as a game engine's screenshot call would write a bigger one.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108020000009077"
    "53de0000000c4944415408d763f8cfc000000301010018dd8db00000000049454e44ae426082"
)


async def screenshot() -> list[str | Image]:
    """Take a screenshot of the game and show it."""
    path = Path(f"shot-{datetime.datetime.now():%H%M%S%f}.png")
    path.write_bytes(PNG)  # the engine saves it
    return [f"screenshot saved to {path}", Image.from_path(path)]


class Screens:
    name = "screens"
    tools = (screenshot,)


class Scripted:
    """A provider that asks for one screenshot, then answers; it says what images it takes."""

    name = "scripted"
    image_limits = ImageLimits(5_000_000, 8000)

    def __init__(self):
        self.seen = []

    def check(self, model):
        return []

    async def aclose(self):
        """Nothing is held open."""

    async def sample(self, walk, model, tools):
        if not isinstance(walk[-1].body, Body.Results):
            yield Part.Call("c1", "screenshot", "{}")
            yield Finish(Stop.Tools)
            return
        self.seen = [image for _, ok, _ in walk[-1].body.outcomes for image in ok.images]
        yield Part.Text("a one-pixel screen")
        yield Finish(Stop.End)


async def main():
    provider = Scripted()
    models = {"m": {"model": "m", "provider": "scripted", "images": True}}
    session = Session.create(model_config("m"), "Be brief.", SystemClock().now())
    driver = Driver(
        session, {"scripted": provider}, read_models(cli={"models": models}), extensions=[Screens()]
    )
    await driver.start()
    cursor = session.cursors()[0]
    await driver.client("test").send(cursor, "show me the game")
    await driver.rest(cursor)
    (image,) = provider.seen
    print(image.mime, image.width, image.height, image.data == PNG)
    await driver.stop()
    session.close()


asyncio.run(main())
```

```text expect
image/png 1 1 True
```

The model must take images: its config says `images: true` (see the configuration guide), and its
provider says what one image may be (`image_limits`; the built-in providers have theirs). Nothing
is resized and nothing is dropped. If the model does not take images, or an image is over its
provider's limits, the call's result is an error the model reads, naming what was refused and
why and keeping the tool's text:

```text
screenshot returned 1 image, not sent: the model local:qwen does not take images (its config has
no `images: true`; set it if the model can see). The tool's text: screenshot saved to shot-1.png
```

A branch that already holds an image and is moved to a model without images fails its next
sample before any request, naming the node: go back before it, or switch back. The base tool
`read` is the reference example: it answers an image file the same way, `Ok` with one line and
the `Image`. An `Outcome.Ok(text, [Image(...)])` from a tool object's `call` works the same.

## Commands

A command is a function in `commands`, offered to a person as `/name`. The same function may also
be a tool. Its docstring is the help text and its parameters become the command's arguments,
read from what the person types (`/count`, `/ralph PROMPT.md 4`) and checked by their hints.

A command that takes a `Cursor` runs *as a step of that cursor*: it gets the cursor's handle and
runs before the `pre_step` hooks. It is refused with `Busy` unless the cursor is at rest, and
aborting the cursor stops it. **The step ends when the command returns**: auto-step is off while
it runs, and after it the cursor rests wherever the command left it, even on a `User` or `Results`
node. No model is asked and no tool runs in a command's step.

To make the model run, turn auto-step on: the next step then starts at once from where the cursor
stands, and samples (or runs the tools of a batch) as usual.

```python
from tau import Body, Cursor


async def again(cursor: Cursor, text: str) -> str:
    """Ask the model again, from here, with `text`."""
    cursor.write(Body.User(text))
    cursor.set_auto(True)  # without this the cursor rests on the new message
    return "asked"
```

`cursor.send(cursor.id, text)` does both in one call (the text goes through `pre_input` like a
person's message); that is how the built-in skills and prompt templates make the model answer. A command without a `Cursor` runs at once, whatever the cursor is
doing. Return a string to show a result; raise to fail (the caller gets `CommandFailed`). To refuse (bad arguments, say) raise `CommandFailed(message)` yourself: the caller gets your message as written, with no traceback, and a `Cursor` command's step does not fail.

An extension whose commands come from files (the built-in `skills`) lists a method `rescan(self)
-> bool`: τ calls it before it lists or runs any command, and it returns whether `commands`
changed (then it has made them again). Keep it cheap when nothing changed: compare what a `stat`
says, never read every file each time.

Two extensions may each have a `/note`. The bare `/note` then names neither, and every command
also has a **qualified name**, `/shouter:count`, that nothing can take. The name `config` is
τ's own.

## Options

`options` names a *frozen dataclass*. Each field is a hint from the same list as a tool's (but not
`CursorId`, `LabelName` or `NodeId`, which need a session), with a plain default (a field with
none must be configured). Read the values with `cursor.options()`,
`node.options()`; they give an instance of your class, and the class's `__post_init__` may refuse
a bad value.

The values come from, in order, `extensions.<name>` in the config files and the `Config` nodes on
the cursor's branch, so an option can be set in these ways:

```json
{ "extensions": { "shouter": { "max_chars": 80 } } }
```

- in `config.json` as above, or with `tau config set shouter.max_chars=80`, which writes that line
  into your user config; a trusted project's `.tau/config.json` can set it too;
- `/config shouter max_chars=80` in a session, for the current branch only;
- the same with `--save`, for the branch and for your config file.

`tau config check` checks the values against the type for every extension it can load.

## Options, settings or administrator keys

A value an extension reads lives in one of three places, by who may change it.

- **Options**: what a client may configure. Every client can read and set them (`/config` is on
  the wire), on any branch.
- **A settings file**: constants of the code, which no client may change and an administrator
  may, by editing the file. It is a module of plain assignments in the extension's package,
  `settings.py`, which the extension reads where it uses them.
- **Administrator keys**: what differs per machine or project and no client may change. They are
  keys of `extensions.NAME` in a config file (`tau config set NAME.KEY=VALUE` writes one), which
  the extension declares as `administrator_keys` and reads with `tau.constants` when it is built.
  `tau config check` checks them, and no client can read or set them.

The built-in `fetch` shows the last two. Its limits are the same on every machine and no client
may raise them, so they are in `tau/_fetch/settings.py`:

```python skip
MAX_BODY = 5 * 1024 * 1024
"""The bytes of a text or HTML body that are read; a larger one is cut there and says so."""
```

and `__init__.py` reads them where it needs them (`from . import settings`, then
`settings.MAX_BODY`). To use other limits, copy the package into your extensions directory as
`fetch/` (a drop-in shadows the built-in of the same key: see [How τ finds an
extension](#how-τ-finds-an-extension)) and edit only the copy's `settings.py`.

Whether it may read from private addresses and how long a call may take differ per machine, so
they are administrator keys:

```json
{ "extensions": { "fetch": { "allow_private": true, "timeout": 30 } } }
```

```python skip
class Fetch:
    name = "fetch"
    administrator_keys = {"allow_private": bool, "timeout": int}

    @classmethod
    def configured(cls, extensions: Mapping[str, Mapping[str, object]]) -> "Fetch":
        given = tau.constants(extensions, "fetch", cls.administrator_keys)  # ConfigError if wrong
        ...
```

`extensions.NAME` holds an extension's options or its administrator keys, not both: when it has
`options`, that object is its options. One that needs both keeps the administrator's values in its
settings file. A built-in is handed the config layers when it is built (`_builtins.py`); a drop-in
or package extension is imported, not built from them, so it has no way yet to reach its
administrator keys.

## Hooks

A hook is an `async` method named for its point. Any subset is fine. A cursor hook is called as
`hook(cursor, subject)` and a tool hook as `hook(node, call)`. The points, in the order a step
reaches them:

| point | when | the hook is given |
|---|---|---|
| `pre_step` | the step begins | nothing |
| `pre_input` | once for each pending input, before it becomes a `User` node | `draft`: the node about to be written |
| `pre_sample` | before the model is asked | `draft` (setting it answers the sample yourself, with no model call) and `tools`, the names of the tools to offer (`None`: all) |
| `pre_reply` | the reply came back, before it is written | `draft`: the `Assistant` node about to be written (a hook that changes its `by` from the provider's makes it a reply `usage` no longer counts) |
| `post_reply` | the reply is in the tree (not run if `pre_reply` left no draft: nothing was written) | `node`: that node |
| `pre_tool` | once for each tool call, before it runs | `call`: a `CallDraft` |
| `pre_result` | once for each tool call, after it ran | `call`, with its `outcome` |
| `post_result` | the tool results are in the tree | `node`: the `Results` node |
| `post_step` | the step ends | `ending`: `Done`, `Halted`, `Failed` or `Aborted` |

What a hook returns:

- `None` carries on to the next hook and the next phase.
- A string **stops**: the later hooks of that point do not run, and the step halts with that
  reason. For a tool hook the string becomes the call's error, so the model reads it: in
  `shouter`, `"the user said no"`.
- An exception fails the step (a tool hook: that one call). The cursor's `CursorView` carries the
  error, the traceback goes to standard error, and the driver goes on.

At one point the hooks run in hook order (next section): the order the extensions load, unless an
extension or the config sets one. A cursor hook acts on its own cursor, through the
`cursor` it is given. It may read the tree, `write` a node under the cursor's `at`, `move` the
cursor, change `subject.draft` (assign a new `Draft`, or `None` to write nothing), and turn
auto-step on or off with `set_auto`. Core checks only that the tree stays valid; it does not
limit what a hook changes. Do not keep a handle after the hook returns: it stops working.

A sample a `pre_sample` draft answers may be a tool batch (`Stop.Tools` with `Part.Call`s): its
calls run like the model's, through `pre_tool` (so permissions apply) and `pre_result`, and the
next sample sees the calls and their results.

A tool hook may rewrite `call.args_raw`, and may set `call.outcome` to an `Ok` or `Err` outcome:
in `pre_tool` that answers the call and the tool does not run; in `pre_result` it replaces the
result.

An extension can add an argument to every tool but its own: `tool_arguments`, a mapping from
the argument's name to its JSON Schema (`{"background": {"type": "boolean", "description":
"..."}}`). The model sees it in each tool's schema; your `pre_tool` hook must take it out of
`call.args_raw` before the tool checks its arguments. The built-in `jobs` adds `background` this
way.

Cursors talk to each other through the scratchpad. `cursor.send(to, text)` adds an input for
another cursor, written by your extension; `cursor.add_item` leaves a note of your own for it.

## Hook order

At each point the first hook that returns a string halts the rest, and every hook works on the
same draft, so which extension runs first matters. Each hook has an **order**, an integer
(default 0), and the hooks at a point run lowest first. Hooks with the same order run in load
order, so with no order set anywhere nothing changes.

An extension declares its own with an `order` attribute: an `int` for every hook it has, or a
mapping from hook point to `int` for some of them.

```python skip
class Budget:
    name = "budget"
    order = {"pre_input": -100, "pre_sample": -100, "post_reply": 100}
```

The conventional values are -100 for a **guard** (a hook that halts: a budget, a
permission), 0 for an edit of the draft, the call or the line, and +100 for an **observer** (a hook that
only records or shows what happened). Any integer works.

The config overrides the declaration: `extensions.NAME.order` is an integer (all the extension's
hooks) or an object from hook point to integer (those hooks; the rest keep what the extension
declared). `tau config set shouter.order.pre_input=-100` writes it, and `--set shouter.order=50`
sets it for one run. A `Config` node cannot: the order is
fixed when the session starts, so it is the same on every branch. A value that is not an integer,
a hook the extension does not have, or an integer for an extension with no hooks is an error in
`tau config check` and stops every start.

`tau ext list --hooks` prints each hook point that has a hook, with its extensions in the order
they run and each one's number; a number the config set says `(config)`. `--json` prints one
object per point instead. (`tau config check` stays silent when the orders are sound.)

```bash
tau ext list --hooks
```

## Showing a status

`cursor.show("3 of 10")` puts a line of text next to the cursor for your extension, and
`cursor.show(None)` takes it away. Every client sees it in the cursor's `CursorView` (`shown`
holds `(extension, text)` pairs), and a frontend draws it somewhere. It is not written to the
log, so a reloaded session has none. `/count` above shows how many nodes it counted.

## Telling the clients

`cursor.tell(text)` sends a `Notice` to every client (`to="john@laptop:tui"`: to one). τ fills in
who said it, your extension, and which cursor it is about, so a client can show
`[myext] text`; you never name yourself. `level` says how loud: `"info"` (the default; for the
record), `"warning"` (the session went on, but not quite as asked, or it costs), `"error"` (what
was asked was not done, or your extension's work failed). `node.tell` in a tool hook is about the
batch's cursor; a tree handle's `tell` takes `cursor=` (or none: the whole session).

## Starting and stopping

An extension that holds something for the whole session (a server process, a timer, a
connection) gives itself an `async def start(self, tree)` and an `async def stop(self)`. Both are
optional, and both must be `async`.

`start` runs once, in load order, before any hook of any extension, before a client connects.
`tree` is a `TreeHandle` for your extension, and unlike a hook's handle it stays live until your
`stop` returns: keep it, and use it from your own tasks (`send`, `add_item`, `open`, `tell`, the
reads). Do not wait inside `start` (`tree.rest` there is a `ValueError`: nothing runs until every
`start` has returned); start a task instead. A `start` that raises, or takes longer than 30
seconds, stops τ from starting, naming your extension.

`tree.spawn(coro)` starts such a task for you: τ cancels and awaits it before your `stop` runs,
and an exception in it is told to every client as an `error` notice from your extension (the
traceback goes to standard error). Your extension goes on. `stop` runs when τ shuts down, in
reverse load order, and has 5 seconds. If your `tools` or `commands` change while it runs (a
server listed new tools), set them and call `tree.reassemble()`: the next step offers the new
tools, and clients are sent the new commands.

```python
import asyncio

from tau import TreeHandle


class Heartbeat:
    """Says it is alive every minute, from start to stop."""

    name = "heartbeat"

    async def start(self, tree: TreeHandle) -> None:
        tree.spawn(self.beat(tree))

    async def beat(self, tree: TreeHandle) -> None:
        while True:
            await asyncio.sleep(60)
            tree.tell("still here")

    async def stop(self) -> None:
        pass  # the beat task is already cancelled


extensions = [Heartbeat()]
```

An administrator can give one extension more time in the config file (not a client: these are
not options), `{"extensions": {"heartbeat": {"start_timeout": 120, "stop_timeout": 10}}}`
([Configuration](configuration.md)).

## When a cursor opens, closes or is aborted

*Proposed for 0.19; the names may change.* An extension that keeps something per cursor can be
told what happens to cursors, and to the session, by more optional `async` methods
(`tau.LIFECYCLE_HOOKS`):

- `on_open(tree, cursor)`: a cursor was opened, by anyone (a client, another extension, a
  sub-agent, a reopen).
- `on_reopen(tree, cursor, closed)`: `cursor` reopens `closed`, and has its labels now.
- `on_close(tree, cursor)`: `cursor` was closed (it is already gone from `tree.cursors()`).
- `on_abort(tree, cursor)`: someone aborted `cursor`; you are told once it is at rest. Going
  elsewhere (`go_to`) and closing are not aborts.
- `session_new(tree)`: once every `start` has returned, for a new session and for one τ
  loaded; if it fails, τ does not start, as for `start`.
- `session_reload(tree)`: the extensions were reloaded.
- `session_close(tree)`: τ is shutting down; it runs before the `stop`s.

They run between steps, one at a time, never inside one. `tree` is a `TreeHandle` for your
extension that works until the method returns (spawn a task to go on longer). One that raises, or
takes longer than your `stop_timeout`, is told to every client as an `error` notice
(`on_close failed: ...`) and changes nothing else: the cursor is closed, or aborted, all the same.

```python
from tau import TreeHandle


class Visitors:
    """Says hello to every new cursor, and goodbye when it closes."""

    name = "visitors"

    async def on_open(self, tree: TreeHandle, cursor: int) -> None:
        tree.tell("hello", cursor=cursor)

    async def on_close(self, tree: TreeHandle, cursor: int) -> None:
        tree.tell(f"cursor {cursor} closed")


extensions = [Visitors()]
```

## When something is wrong: stop, or warn and start

There are three ways for an extension to say something is wrong, by whose mistake it is.

- **Stop the start: raise.** A mistake in a file (an unknown key, a value of the wrong type, a
  setting that cannot work) raises when the extension is built or in `start`, and τ does not
  start: it says what is wrong and how to start without your extension.
- **Warn and start: list `warnings`.** Something outside τ's files is missing or broken (a key not
  set in the environment, a server that is not there): the extension loads without that part, and
  says so in `warnings`, a list or tuple of one-line strings set when it is built. τ prints each
  as it starts, and `tau config check` and `tau ext list` show them. A `warnings` that is not a
  sequence of strings is a `DefinitionError`. The built-ins do this: `skills` for a file it cannot
  use, `mcp` for a server it skipped, `search` for its key.
- **Tell the clients: `tree.tell(text, level="warning")` from `start`.** A notice told to everyone
  during `start` stands: every client gets it after its snapshot, those that connect later too,
  until your extension stops. Use it for what a person at a client should see, such as each of
  your `warnings`; what goes wrong later is told as it happens.

```python
from tau import TreeHandle


class Mirror:
    name = "mirror"

    def __init__(self, url: str | None) -> None:
        self.tools = (self.mirror,) if url else ()  # never offer a tool that can only fail
        self.warnings = () if url else ("warning: mirror: MIRROR_URL is not set",)

    async def start(self, tree: TreeHandle) -> None:
        for warning in self.warnings:
            tree.tell(warning, level="warning")

    async def mirror(self, path: str) -> str:
        """Copy `path` to the mirror."""
        return f"copied {path}"
```

## Making a change undoable

A change your extension makes that a person may want to take back (a new line it moves the cursor
onto, files it writes) leaves an undo marker, `cursor.write(UndoMarker(...).body())`, and `/undo`
follows it. A change outside the tree also needs `async def reverse(self, cursor, marker)`, which
`/undo` calls to put things back before it moves the cursor. The marker's shape and the rules are
in [Conventions](conventions.md).

## Asking a question

`await cursor.ask(text, expect=str)` stops your hook or command until someone answers, then
returns the answer checked and converted by `expect`. It is `None` if the question was declined,
so check for it. `expect` is any hint from the list above, and the answer's schema reaches the
frontend, which can offer the choices: `Literal["yes", "no"]` is a menu, `bool` a yes or no,
`Path` a filename that completes with Tab. `node.ask` does the same in a tool hook, on the
cursor whose tool call it is.

Every client is shown the question, and the first good answer wins. `to="john@laptop:tui"`
reserves it for that client while it is connected; if it is not, or disconnects, the question goes
to the **pool**, the questions anyone may answer. While it waits, the cursor is busy. Aborting the cursor, or going to another node, declines
every open question, so a hook must expect `None`. With nobody connected, the question waits.
[Writing a frontend](frontends.md) shows how a client answers.

## Counting tokens

`await cursor.count()` answers what the walk to the cursor's node will cost as a request: a
`RequestCount` whose `total` is a `Count` (`tokens`, `basis`, `bound`, and `upper`, their
sum) and whose `nodes` hold a count for each node, so an extension can see how big a part of the
conversation is without guessing from its characters. `count(at=node_id)` counts another node's
walk, and a tool hook's `node.count()` the batch's. Every count is what the servers reported
where a report covers it (`basis` is `reported`), and for what none does, such as your new
message, the node's bytes as a ceiling (`ceiling`; `upper` is the most it can be). Counts add, and
a sum is as weak as its weakest part.

An extension can do better for the nodes no report covers by offering a **counter**: an attribute
`counter` holding an object with `count(job)`, which returns a `CounterAnswer` with a count for
some of `job.unreported`. It runs in a thread, so it must not touch the network. It cannot change
a report: an answer for a node a report covers fails the count with a `DefinitionError` naming the
extension. The counter also has `observe(observation)`: the driver calls it after every reply
that reports its usage, with the reply's usage and the span it proved (`cursor.spans()` lists
them), which is what a counter learns from. Only one loaded extension may offer a counter, and
`cursor.counter` is its key (`None` if there is none). The built-in `tokens` offers one, so yours
loads only after `tau ext disable tokens`. [The built-ins guide](built-ins.md#a-long-conversation-can-be-shortened) shows
what compaction does with the counts.

## Testing it

Drive the extension with a scripted model: a *provider* that plays back replies. Providers are
the model APIs; one is an object with `name`, `check`, `aclose` and an async generator `sample`.
This one yields the parts you give it. With it, you can run the extension through real steps, tool
calls and questions, with no network.

This program runs `shouter` together with a second extension, `tidy`, that edits what is
written and what the model is offered.

```python file=tidy.py
from tau import Body, Cursor, Draft, Subject


class Tidy:
    name = "tidy"

    async def pre_input(self, cursor: Cursor, subject: Subject) -> str | None:
        draft = subject.draft
        assert draft is not None and isinstance(draft.body, Body.User)
        subject.draft = Draft(Body.User(draft.body.text.strip()), draft.delivers, draft.by)
        return None

    async def pre_sample(self, cursor: Cursor, subject: Subject) -> str | None:
        subject.tools = ["shout"]
        return None


extensions = [Tidy()]
```

```python
import asyncio
import json

import shouter
import tidy

from tau import (
    Body,
    CursorView,
    Driver,
    Finish,
    Outcome,
    Part,
    Session,
    Stop,
    SystemClock,
    model_config,
    read_models,
)


class Scripted:
    """A provider that plays back replies: each is the parts to yield, and the stop."""

    name = "scripted"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.offered = []  # the tool names each sample was offered

    def check(self, model):
        return []  # no problems with the model's settings

    async def aclose(self):
        """Nothing is held open."""

    async def sample(self, walk, model, tools):
        self.offered.append([t.name for t in tools])
        parts, stop = self.replies.pop(0)
        for part in parts:
            yield part
        yield Finish(stop)


async def main():
    provider = Scripted(
        ([Part.Call("c1", "shout", json.dumps({"text": "hello"}))], Stop.Tools),
        ([Part.Text("done")], Stop.End),
    )
    models = {"scripted": {"provider": "scripted", "models": {"m": {"model": "m"}}}}
    session = Session.create(model_config("scripted:m"), "Be brief.", SystemClock().now())
    driver = Driver(
        session,
        {"scripted": provider},
        read_models(cli={"models": models}),
        extensions=[*shouter.extensions, *tidy.extensions],
    )
    await driver.start()
    client = driver.client("test")
    cursor = session.cursors()[0]

    async def answer_questions():
        """The frontend's part: say yes to everything asked."""
        async for event in client:
            if isinstance(event, CursorView):
                for question in event.questions:
                    yes = True if question.schema["type"] == "boolean" else "yes"
                    await client.answer(question.id, yes)

    answering = asyncio.create_task(answer_questions())

    await client.send(cursor, "  shout hello  ")
    await driver.rest(cursor)
    walk = session.tree.walk(session.cursor(cursor).at)
    assert walk[3].body == Body.User("shout hello")  # tidy stripped the input
    assert provider.offered == [["shout"], ["shout"]]  # and offered only shout
    results = walk[5].body
    assert isinstance(results, Body.Results)
    assert results.outcomes[0][1] == Outcome.Ok("HELLO")  # shouter ran the tool

    assert await client.run(cursor, "count", {}) == "1 nodes"  # /count, asked about, answered yes

    await driver.stop()
    await answering
    session.close()
    print("shouter works")


asyncio.run(main())
```

For your own tests you will usually want the scripted provider to fail too: yield a
`Part.Text`, then raise `SampleError("overloaded")` to see how your hooks behave on a failed
sample.

## How τ finds an extension

Every way of loading uses the same rule for what a file provides: **a module with a `name` (a
string) is itself the extension; otherwise it must define `extensions = [...]`**, a non-empty
list of extension objects, added in order. A name is ASCII letters, digits, `_` and `-`: a `:` would
break `/shouter:count`, and a `.` would break `tau config set shouter.max_chars=80`.

The places an extension can come from, in the order they load (hooks with the same order run in it; see Hook order). A
**drop-in** is a `.py` file or a package directory in an `extensions/` directory; names starting
with `.` or `_` are ignored.

| source | where | key | on unless |
|---|---|---|---|
| built-in | inside τ (`agents`, `attachments`, `bash_guard`, `base_tools`, `code`, `compaction`, `fetch`, `hooks`, `jobs`, `mcp`, `permissions`, `prune`, `recall`, `router`, `search`, `session`, `skills`, `step_limit`, `token_calls`, `tokens`, `undo` and `usage`, and the key `retry` for the provider wrapper) | its name | `load` says off |
| package | the `tau.extensions` plugin group of an installed package | the registration's name | `load` says off, or `--no-extensions` |
| user | `$TAU_HOME/extensions/NAME.py` or `NAME/` | `NAME` | `load` says off, or `--no-extensions` |
| project | `.tau/extensions/NAME.py` or `NAME/` in a trusted project | `NAME` | the project is untrusted, or `load` says off, or `--no-extensions` |
| `-e` | a path or a key on the command line | the file's name without `.py` | never: naming it is the consent |

The `tau` extension (`/model`) always loads first, and `session_name` (`/name`) always loads.

Try the file above. `-e` names it once, for this run:

```bash
tau ext list -e shouter.py
```

It prints a row per source and why it is on or off; under one that is on, a line per command
with the first sentence of its docstring (so a command's docstring should start with what it does),
then its tools.

`tau ext list --json` prints one JSON object per source, one per line (JSON lines), so `grep` and
`jq` work on it line by line; it is not one JSON array.

To keep it, put it in your user drop-ins:

```bash
mkdir -p "$TAU_HOME/extensions"
cp shouter.py "$TAU_HOME/extensions/"
tau ext list
tau config set shouter.max_chars=80
tau config check
```

A project can carry its own extensions in `.tau/extensions/`. They are code that runs with your
authority, so they load only after you approve the project with `tau trust`. Approval pins the
exact bytes, and a changed file is untrusted again. `tau ext list` says `untrusted` for them
until then. [Configuration](configuration.md#projects-and-trust) has the details. τ trusts anything
running as you, including the model's own tools, so to protect your hooks and extensions from being
changed, run τ in a sandbox where they are read-only.

An installed package can offer extensions through the `tau.extensions` plugin group in its
`pyproject.toml`. The value is a *module* that follows the same rule, not `module:attribute`:

```toml
[project.entry-points."tau.extensions"]  # rules: allow(entry): the name of the Python packaging table
shouter = "my_package.shouter"
```

When the same key appears in two sources, the later source in the table **shadows** the earlier:
a project's `shouter.py` replaces the user's `shouter.py`, and `-e ./search.py` replaces the
installed `search` package. A shadowed source is never imported, and `tau ext list` says what
shadowed it. Two sources of one row with one key, two extensions with one name, and two tools with
one name are errors.

To turn a source off, or back on, without deleting it:

```bash
tau ext disable shouter
tau ext list
tau ext enable shouter
```

This writes `"load": { "shouter": false }` into your user config. `--no-extensions` turns off the
package, user and project rows for one run, and `-e` still loads what you name.

The tools the model starts with, `read`, `write`, `edit`, `grep`, `find` and `bash`, come from a
built-in extension, `base_tools`. `tau ext disable base_tools` (or `"load": { "base_tools": false }`)
starts sessions without them; `--no-extensions` does not, it skips only packages and drop-ins.
`tau ext list` shows what is left. Then the model has only the tools your extensions list. To have fewer of them, turn `base_tools` off and
list the ones you want (`from tau import ReadTool`, in your extension's `tools`), or put a
drop-in named `base_tools` where it shadows the built-in. A program that builds a `Driver` itself
gives it `tools=base_tools(cwd)`.

**A source that fails to load stops τ from starting**, and the message names the source, the
error, and the way past it (`tau ext disable KEY`, or `--no-extensions`). A guard extension that
silently failed to import would leave the session unguarded, so τ does not carry on without it.
Every failing source is reported at once.

## Where to look next

- [`examples/speculative/`](../../examples/speculative/): five larger extensions (a loop, a
  game master, a tree search, an agent that inspects its harness, plan mode), each with a note on
  what it needed from τ. The router and the bash guard started there and are
  [built-ins](built-ins.md) since 0.18.
- [The reference for extensions](../reference/extensions.md): every handle method and its
  signature, from the docstrings.
- [`docs/design/glossary.md`](../design/glossary.md), under "Hooks": the exact rules.
