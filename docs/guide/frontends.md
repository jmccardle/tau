# Writing a frontend

A frontend shows a session and takes input: a terminal UI, an editor panel, a script, a bot.
It holds a **`Client`**, one object that does everything a frontend may do. Apart from opening a
session and taking a client from it, a frontend never touches the driver, the session or the
providers. There are two kinds of client, and the code that uses one is the same for both:

- **local**: your program starts the session itself, and `driver.client(id)` makes a
  `LocalClient`;
- **remote**: another process runs `tau serve`, and `RemoteClient.connect(socket, id)` makes a
  `RemoteClient` over its Unix socket (`RemoteClient.connect_http(url, token, id)` over its HTTP
  edge). A client in another language speaks
  [the wire protocol](protocol.md) instead.

`open_client` picks for you: it opens the session the flags name, as a remote client of the
`tau serve` that holds it, else as a local one.

[`examples/chat.py`](../../examples/chat.py) is a whole small frontend (a line chat, with
commands, questions and Tab completion) over a local client. The examples here use the mock
model, which echoes what it is sent, so they need no server:

```json file=$TAU_HOME/config.json
{
  "default_model": "mock:echo",
  "models": { "mock": { "provider": "mock", "models": { "echo": { "model": "echo" } } } }
}
```

## Open a session and get a client

`open_client` is the start `tau` itself uses. It reads the same flags (`-c`, `--session`, `-e`,
`--append-system-prompt`...). If the session they choose is held by a running `tau serve`, it
**attaches**: the client is a `RemoteClient` of that server. Otherwise it runs `start_session`,
which loads the config, the extensions and the system prompt, creates or opens the session and
starts the driver, and the client is a local one. Add the flags to your own parser with the
parent parsers `session_flags()` and `extension_flags()` (and `option_flags()` for `--set`), and
pass what it parsed.

```python
import argparse
import asyncio
import os
from pathlib import Path

from tau import open_client
from tau.cli import extension_flags, session_flags


async def main() -> None:
    parser = argparse.ArgumentParser(parents=[extension_flags(), session_flags()])
    args = parser.parse_args(["--no-session"])  # a real program passes sys.argv[1:]
    opened = await open_client(args, client="me@here:guide", environ=os.environ, cwd=Path.cwd())
    client, cursor = opened.client, opened.cursor
    print("client", client.id, "is on cursor", cursor, "of session in", opened.started.cwd)

    await opened.close()


asyncio.run(main())
```

What to know:

- **The id** of a client (`john@laptop:tui`) says who is acting. Nodes you write are authored
  `Frontend(id)`. Keep it stable across reconnects.
- **A local start changes the process's working directory** to the session's, so the base
  tools, path completion and relative paths all agree with it. An attached client does not: the
  server's directory is `opened.welcome.cwd`.
- **`opened.cursor`** is the cursor to show. Every cursor of a session may have been closed, and
  this reopens the first one if so: a new cursor at its last node, with its labels.
  `opened.snapshot` holds the events that were read to find it (the snapshot, up to `Labels`), so
  you can draw from them. `opened.welcome` is the server's `Welcome`, or for a local start the
  same fact (session id, directory, pid); it is `None` for a session kept in memory.
- **Attaching has limits.** The server's extensions and options are loaded already, so `-e`,
  `--no-extensions` and `--set` are a `ConfigError` for a session a server holds, as are `--model`
  and the prompt flags (as for any existing session). A `--fork` or a new session never attaches.
- **It can refuse**, and a frontend should print the message and stop: `ConfigError`,
  `TrustError` (an untrusted project: run `tau trust`), `ExtensionLoadError`, `UnknownSession`,
  `Leased` (another process holds that session and is no server; `tau --fork` copies it). Pass
  `prompts=tau.prompts(stdin, stdout)` and a terminal gets asked to trust a project or pick among
  several models, instead of failing.
- **`opened.close()`** closes the client, and for a local start stops the driver and releases the
  session. A session that was never used is deleted. `opened.started` is the `Started` of a local
  start (`None` when attached) if you need the driver or the session.
- **Make sure `opened.close()` runs when your program is told to stop.** Stopping the driver runs
  each extension's `stop`, and that is what ends the processes extensions started: hook
  commands, MCP servers, a running `bash` command. A Python program that dies of SIGTERM (`kill`)
  or SIGHUP (its terminal closed) runs no `finally`, and leaves them running. Turn both into
  cancellation, as `asyncio.run` already does for SIGINT: `loop.add_signal_handler` for each,
  cancelling the main task, then exit 128 + the signal. `examples/common.py`
  (`run_until_signalled`) does this; `tau -p`, the terminal UI and `tau serve` do it too. Windows
  has no SIGHUP and its event loop no `add_signal_handler`.
- A program with its own extensions passes `own=[MyExtension()]`. A program with its own system
  prompt passes `system=`, a function that is given the working directory and the loaded config
  and returns the text; the prompt flags are then an error, since they would be ignored.

## Events

A client is also an event stream: `async for event in client`. The first events are a snapshot
(`Commands`, a `CursorView` for every open cursor, a `CursorGone` for every closed one, then
`Labels`), and then changes as they happen. There are seven kinds:

| event | meaning |
|---|---|
| `CursorView` | one cursor, whole: `at`, `busy`, `auto`, the open `questions`, pending `items`, how the last step `ending` ended and the `hook_error` if a hook failed, the `model`, and what extensions `shown` |
| `Appended` | nodes added to the tree, bodies included, in id order |
| `Live` | a reply arriving: `delta` is a `TextDelta`, `ThinkingDelta`, `CallNamed`, `CallArgs` (a tool call being written) or `ToolProgress`. Only for cursors you `watch`. |
| `Labels` | every label and its cursor, whenever one changes |
| `CursorGone` | a cursor was closed; drop it. `at` is where it ended |
| `Commands` | every command's `Form`, whole: first in the snapshot, then whenever the commands change (an extension started, a reload, a skill file added) or the models do. Keep the last one; it also means the options forms and the `models()` you hold may be stale |
| `Notice` | a message for this client: an extension's `tell` (which goes to every client unless it names one), a command's progress, or an input that a hook refused (which goes to its author). `extension` says who (`None`: τ itself), `cursor` which cursor it is about (`None`: the session), and `level` how loud: `info`, `warning` or `error` |

`Live` is a preview: it is never in the tree and nothing is lost if you ignore it. The node that
follows in `Appended` is the record. So a client draws the deltas as a layer over the cursor, and
replaces them with the node when it arrives. A client hears `Live` only for the cursors it passes
to `watch`, which starts with what each running sample has already streamed.

This program prints a transcript. It waits for the cursor to go busy and then come to rest, which
is how a frontend knows a turn is over.

```python
import argparse
import asyncio
import os
from pathlib import Path

from tau import Appended, CursorView, Live, Notice, TextDelta, open_client
from tau.cli import extension_flags, session_flags


async def listen(client, cursor, rested: asyncio.Event) -> None:
    working = streaming = False
    async for event in client:
        match event:
            case Live(cursor=c, delta=TextDelta(text=text)) if c == cursor:
                print(text, end="", flush=True)
                streaming = True
            case Appended(nodes=nodes):
                if streaming:
                    print()  # end the line the deltas were drawn on
                    streaming = False
                for node in nodes:
                    by = type(node.by).__name__
                    print(f"[node {node.id}: {type(node.body).__name__} by {by}]")
            case CursorView(cursor=c, busy=busy) if c == cursor:
                if working and not busy:
                    rested.set()
                working = working or busy
            case Notice(text=text, extension=extension):
                print(f"\n[{extension or 'tau'}] {text}")


async def main() -> None:
    parser = argparse.ArgumentParser(parents=[extension_flags(), session_flags()])
    opened = await open_client(
        parser.parse_args(["--no-session"]),
        client="me@here:transcript",
        environ=os.environ,
        cwd=Path.cwd(),
    )
    client, cursor = opened.client, opened.cursor
    await client.watch([cursor])
    rested = asyncio.Event()
    listener = asyncio.create_task(listen(client, cursor, rested))

    await client.send(cursor, "What is 2 + 2?")  # input, with auto-step on
    await rested.wait()

    await opened.close()  # ends the stream, so the listener ends
    await listener


asyncio.run(main())
```

```text expect
[node 3: User by Frontend]
mock: What is 2 + 2?
[node 4: Assistant by Provider]
```

An event stream can end three ways, and a frontend has one rule for all: catch
`ConnectionError`, then connect again.

- the stream just ends: the driver stopped;
- it raises `CutOff` (a `ConnectionError`): the client fell behind. The buffer is bounded
  (`driver.client(id, buffer=256)`): when it fills, `Live` events are dropped first, and a backlog
  of other events cuts the client off. Read the stream promptly;
- it raises `ConnectionError`: the driver failed, and the message says how.

Every call on a closed, cut-off or stopped client raises `ConnectionError` too. After a reconnect,
a client starts again from a snapshot and reads `walk(at)` for the nodes it needs. There is no
resume: the log is the truth.

## Calls

All calls are `async` and act for the client's id. In groups:

- **Conversation**: `send(cursor, text)` adds input and turns auto-step on; `input` adds without
  turning it on, and `step(cursor)` runs one step of a cursor at rest (`Busy` otherwise).
  `abort(cursor)` aborts the step and declines its open questions. `set_auto(cursor, on)`.
  `remove_item(cursor, item)` takes back an input you added (the id `input` or `send` returned)
  while the cursor has not taken it: `LookupError` once it has (or while a `pre_input` hook is
  being offered it), `PermissionError` for another
  client's or an extension's item. It wakes nothing.
- **Images** (D31): `send(cursor, text, images)` and `input` take up to 20 `tau.ImageInput`s,
  each `ImageInput.of(png_bytes)` (a PNG, JPEG, GIF or WebP file's bytes, at most 20 MiB) or
  `ImageInput(sha256=...)` for an image the session already holds. A model that does not take
  images (its config lacks `images: true`) refuses them with `ValueError`, and nothing is added.
  `image(sha256)` answers an image's bytes as base64, to draw a node's `Image`.
- **Moving**: `go_to(cursor, node)` moves the cursor, aborting a busy step, and turns auto-step
  off. Going to an earlier node and sending is how you branch. `open(node)` makes a new cursor
  there; `close_cursor` and `reopen`; `set_label` and `remove_label`;
  `set_reference(cursor, node)`, a cursor's reference (`None` clears it), shown in its `CursorView`.
- **Reading**: `node(id)`, `walk(id)` (root to the node), `children(id)`, and `nodes(start,
  limit)` for reading the whole tree in ranges. Node ids are dense and a node never changes, so
  cache them.
- **Models**: `models()` answers every model of the driver's config as a `tau.ModelInfo`: its
  qualified `name` (what `CursorView.model` holds), `provider`, `context_window`, `max_tokens`,
  `images` (the `ImageLimits` one image is held to, or `None` when the model takes none), `price`
  (a `ModelPrice` of exact decimal strings in USD per million tokens, or `None`) and `default`.
  It is the config the samples use, every layer folded (the user's file, the project's, `--set`),
  so a context meter or a cost reads the model a cursor is on with `CursorView.model` and looks it
  up here; never parse τ's config files. It never holds a URL, a key or a provider option. It
  changes only when the driver reads its config again; a `Commands` event is sent then, so call
  `models()` again on each `Commands`.
- **Commands and options**: below.
- **Questions**: below.

A call that fails raises a typed error. The common ones: `Busy` (the cursor is not at rest),
`NoSuchCursor`, `CursorClosed`, `NoSuchNode`, `NoSuchLabel`, `ValueError` (a value the driver
refuses), `ConfigError`. [The reference](../reference/errors.md) lists them.

## Command lines

A person types `/count` or `/model mock:echo`. The client reads the line for you:

- The `Commands` event carries every command as a `Form`: its `name`, `description`, and the
  `schema` of its arguments (JSON Schema, with `"format"` on the named types such as `"node"`
  or `"path"`), and the `extension` that owns it. It comes first on the stream and again whenever
  the commands change, so a palette drawn from the last one is never stale.
  `await client.commands()` returns the same forms, for a program with no stream.
- `await client.parse_line(cursor, line)` reads a line that starts with `/` into a `Parsed`:
  the `command`, its `args`, and `missing`, the required arguments not yet given, in order. Ask
  the person for each one, add it to the line (`name=value`), and parse again.
- `await parsed.run(client, cursor)` makes the call and returns the command's result, a string
  or `None`. It raises `CommandFailed` if the command did.
- `await client.complete_line(cursor, line)` returns what could finish the last word: command
  names after `/`, then the values of the argument, such as models or paths. This is for Tab.
  Each is a `Completion`: insert its `value` (it replaces the word being typed), and in a list
  show its `label` (or the `value` when it has none) with its `detail` dimmed beside it: a
  command's description, a file's size, a model's provider, context window and price, a node's first
  line. `client.complete(cursor, named, prefix)` answers the same items for one named type.

`parse_line` raises `UnknownCommand` for a name nobody has. A frontend then sends the line as
text, with a warning, so the model can read a `/word` that is not a command. A bare name that two
extensions share is a plain `LookupError` ("/note is two commands: /a:note, /b:note"), which a
frontend shows without sending; the qualified `/a:note` always works.

A command that takes a `Cursor` runs as a step of that cursor, so it needs the cursor at rest and
**takes as long as it takes**: `run` returns when the command finishes. The step ends with the
command: the cursor rests wherever the command left it, unless the command turned auto-step on
to have the model answer (a skill or prompt template does), and then the next step follows at once. A frontend therefore runs
it as a task, so that it can still answer a question the command asks. `/config EXTENSION name=value`
is read as an extension's options (`client.options(cursor, extension)` is the form, and
`--save` in the line sets `parsed.save`), and `parsed.run` makes the call to `client.configure`.

## Questions

An extension that calls `cursor.ask(...)` puts an `OpenQuestion` in that cursor's `CursorView`:
an `id`, the `text`, the `extension` that asked, `to` (a client id, or `None` for anyone) and the
`schema` of the answer.
It stays there until someone answers, and the cursor is busy meanwhile.

- `await client.answer(question.id, value)` answers it. `value` is JSON: a string, number,
  boolean, list, or `None` to **decline**. The first good answer wins.
- A wrong value raises `ValueError` naming the problem, and the question stays open: show the
  message and ask again.
- An answer to a question that is closed or unknown raises `LookupError`. To a question meant for
  another client, `PermissionError`.
- `commandline.value(text, schema)` reads typed text by the schema (`"3"` into an integer,
  `"yes"` into one of a `Literal`'s values), and `commandline.values(schema, prefix, client,
  cursor)` says what could finish it, for Tab.

A frontend should show the question's text, the choices the schema gives (`enum`), and let the
person decline.

A question belongs to the cursor, not to a client. `to` reserves it for one client while that
client is connected. If that client is not connected, or disconnects, the question goes to the
**pool**: the questions anyone may answer. With no client at all, it waits.

This program runs a command that asks a question, with a tiny extension (`greeter.py`) loaded by
`-e`. It parses the line, runs it in a task, and answers when the question appears.

```python file=greeter.py
from tau import Cursor


class Greeter:
    name = "greeter"

    def __init__(self) -> None:
        self.commands = (self.greet,)

    async def greet(self, cursor: Cursor) -> str:
        """Ask who is there, and greet them."""
        name = await cursor.ask("Who is there?", str)
        return "nobody came" if name is None else f"hello, {name}"


extensions = [Greeter()]
```

```python
import argparse
import asyncio
import os
from pathlib import Path

from tau import CursorView, open_client
from tau.cli import extension_flags, session_flags
from tau.commandline import value


async def answer_questions(client) -> None:
    """The frontend's part: show a question and send an answer (here, always `Ada`)."""
    async for event in client:
        if isinstance(event, CursorView):
            for question in event.questions:
                print("asked:", question.text, question.schema)
                await client.answer(question.id, value("Ada", question.schema))


async def main() -> None:
    parser = argparse.ArgumentParser(parents=[extension_flags(), session_flags()])
    args = parser.parse_args(["--no-session", "-e", "greeter.py"])
    opened = await open_client(args, client="me@here:commands", environ=os.environ, cwd=Path.cwd())
    client, cursor = opened.client, opened.cursor
    answering = asyncio.create_task(answer_questions(client))

    print([c.value for c in await client.complete_line(cursor, "/gr")])
    parsed = await client.parse_line(cursor, "/greet")
    print(parsed.command.name, parsed.missing)  # nothing is missing: it takes no arguments
    print(await parsed.run(client, cursor))

    await opened.close()
    await answering


asyncio.run(main())
```

```text expect
['/greet']
greet ()
asked: Who is there? {'type': 'string'}
hello, Ada
```

## Over the wire

`tau serve` runs one session and serves it on a Unix socket in `$TAU_HOME/serve/` and on an HTTP
edge on loopback (port 3393 if it is free, else any free port). Any number of clients may connect,
so a terminal UI, an editor and a script can share one session. The server is a normal start: it
takes the same session, extension and prompt flags, and it changes into the session's working
directory. `-d` runs it in the background, and `--json` prints a record of one object: the
`socket`, the edge's `url`, `host`, `port` and `token`, the `pid`, the `session`, the `cwd`, the
`protocol` number, the τ `version`, and `started` (false if it was already running). The record is
also the file `$TAU_HOME/serve/<session id>.json` (readable by you alone), so a second frontend
finds it by listing that directory.

```bash
tau serve -d --json --name wire > record.json
cat record.json
```

`RemoteClient.connect(socket, id)` connects and says `hello`. It is a `Client`: the code above
works on it unchanged.

```python
import asyncio
import json

from tau import CursorView, RemoteClient


async def main() -> None:
    record = json.load(open("record.json"))
    async with await RemoteClient.connect(record["socket"], "me@here:remote") as client:
        print(client.welcome)
        cursor = None
        async for event in client:  # the snapshot comes first
            if isinstance(event, CursorView):
                cursor = event.cursor  # a real client shows every cursor
                break
        await client.watch([cursor])
        await client.send(cursor, "hello over the wire")
        working = False
        async for event in client:  # until the cursor goes busy, then rests
            if isinstance(event, CursorView) and event.cursor == cursor:
                if working and not event.busy:
                    break
                working = working or event.busy
        reply = (await client.walk(event.at))[-1]
        print(reply.body.parts[0].text)


asyncio.run(main())
```

```text expect
Welcome(protocol=4, version='<*>', session='<*>', cwd='<*>', pid=<*>)
mock: hello over the wire
```

`RemoteClient.connect_http(url, token, id)` is the same client over the HTTP edge, for a program
that cannot reach the socket (another container, Windows):

```python
import asyncio
import json

from tau import RemoteClient


async def over_http() -> None:
    record = json.load(open("record.json"))
    async with await RemoteClient.connect_http(record["url"], record["token"], "me@here:http") as c:
        print(c.welcome.session == record["session"])


asyncio.run(over_http())
```

```text expect
True
```

```bash
tau serve --stop --session wire
tau sessions
```

Things that differ from a local client, and how they are the same:

- **Values must be JSON.** What you pass to `answer`, `run` and `configure` crosses the wire as
  JSON, so a `Path` that works locally fails remotely. Pass strings.
- **Errors keep their class.** `RemoteClient` raises the same `Busy`, `NoSuchCursor`,
  `ValueError`, `LookupError` and `UnknownCommand` a local client does, by the code the server
  sent. `ProtocolMismatch` means the server speaks another protocol version
  (`tau.PROTOCOL` is the one this client speaks); `ProtocolError` is a message the server refused as invalid (not JSON-RPC, or no such method).
- **Order.** A response arrives after the events its call caused: when `open` returns 3, the
  `CursorView` of cursor 3 has already arrived.
- **A connection is not a client.** If yours drops, its `watch` is gone, but a command it started
  keeps running, and the questions asked of it go to the pool for others to answer.
- **A reconnect is a new client** with the same id: connect again, `watch` again, read `walk(at)`.
- **A server that stops** ends your stream (`end`), or raises `ConnectionError` if the driver
  failed.

The socket has no token: its file permissions are the whole security. The HTTP edge's token is
in the record, which only you can read, and every request carries it; a web page from another
origin is refused unless `--allow-origin` names it. The edge listens on loopback; `--host` with
`--allow-network` opens it to the network (put TLS in front of it). `--port N` binds exactly N or
fails. Run `tau serve` in a terminal and it prints a URL with the token in its fragment
(`http://127.0.0.1:3393/#token=...`); `--quiet` leaves it out. `--no-unix` and `--no-http` turn
one transport off. D29 has the details.

**A web client** is served by the edge itself, and `ffwf-tau` installs it (the `ffwf-tau-web`
wheel, package `tau_web`): a plain `tau serve` serves it, without a token, from the same origin as
the wire. `--web-root DIR` serves another built client's files instead, and `--no-web` serves none.
The client reads the token from the URL's `#token=` (a browser never sends the fragment to the
server) and sends it as `Authorization: Bearer` on `/stream`. The banner then says `open:` before
that URL (`for a web client:` with `--no-web`). With `--no-web`, `/` is a short page saying so. If
the client is missing from a broken install, the server warns on stderr and `/` is a help page that
says the install is broken and how to fix it (reinstall `ffwf-tau`, or `--web-root`).

## The terminal UI

`tau` with no `-p` is a frontend like the ones above: `tau.tui.TauApp` is a Textual app over a
`Client`, and it touches nothing else. `tau` opens the session the flags name with `open_client`
(a trust question is asked on the plain terminal before the screen opens) and runs the app on
the same event loop as the driver, so a session you start and a session a `tau serve` holds are
the same screen. If the connection to a server drops, the app connects again with the same client
id and redraws from the new snapshot; if the session itself fails, the screen says so, keeps the
transcript readable, and `tau` exits 1 when you quit.

You can embed it, and test one with Textual's pilot:

```python skip
app = TauApp(
    client, cursor, welcome=opened.welcome, home=tau_home, cwd=cwd, snapshot=opened.snapshot
)
async with app.run_test(size=(120, 40)) as pilot:
    await pilot.press(*"hello", "enter")
    print(app.screen_text())
```

When the person asks for another session (Ctrl+O, Ctrl+N), `run_async` returns with `app.switch`
set to a `tau.tui.Switch` (the session id, or `None` for a new one): closing this session and
starting the other is the embedder's, as `tau` does it by replacing its own process. Give the app
`sessions=` (the sessions directory) for Ctrl+O to list.

What the person sees and types is [The terminal UI](tui.md): the screen, the keys, the cursor bar,
the tree, the pickers, themes, and how it attaches to a server.

## A client in another language

[`examples/ratatui`](../../examples/ratatui/README.md) is a chat client of `tau serve` in Rust,
with ratatui: a cursor's conversation with live text, a line to type, Esc to abort, questions
answered or declined, a tree browser (Ctrl+G: the viewed cursor's walk, other branches as stubs,
go to, open, view another cursor, label), `/config` forms built from the options' JSON Schema, and
a fresh `hello` after a cut-off. It reads the whole tree through `nodes` pages. It shares no code with τ and
its wire types are generated from [`protocol.schema.json`](../protocol.schema.json) at build
time, so it is the proof that the schema, [the protocol page](protocol.md) and nothing else are
enough to write a frontend. Read its README for how the types are generated and which parts of the
envelope a client writes by hand.

## What to build on

- `tau.commandline` (`parse`, `completions`, `value`, `values`) is the pure line-reading library
  behind `parse_line`, for a frontend that has the forms already and wants no round trip.
- `tau.to_markdown`, `tau.list_sessions`, `tau.find_session` and `tau.rename_session` are what
  `tau export`, `tau sessions` and `/name` use.
- [The reference for clients](../reference/clients.md) and for [events](../reference/events.md)
  have every signature.
