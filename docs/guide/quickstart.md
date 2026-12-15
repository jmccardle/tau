# Quickstart

Install τ, write a config with one model, talk to it, and look at what you did.

`tau` opens the terminal UI. `tau -p` sends one message and prints the answer, and `tau` also
inspects, configures and serves sessions.

## Install

τ is the package `ffwf-tau`. It needs Python 3.12 or later and installs the `tau` command. Until
a release is on PyPI, build it from a checkout (Rust is needed for that):

```bash skip
python3.12 -m venv .venv
.venv/bin/pip install -U 'pip>=25.1'        # --group needs pip 25.1
.venv/bin/pip install --group dev
VIRTUAL_ENV=$PWD/.venv .venv/bin/maturin develop --release
source .venv/bin/activate                   # puts `tau` on your PATH
```

Everything τ keeps lives in `$TAU_HOME`, which is `~/.tau` unless you set it. The examples in this
guide run with a temporary `TAU_HOME` and the mock model, which needs no server and no key.

## A config with one model

`$TAU_HOME/config.json` names your models. A **group** holds what its models share (here, the
server) and a model's **qualified name** is the group, a colon and the model: `local:qwen`.

```json file=$TAU_HOME/config.json
{
  "default_model": "local:qwen",
  "models": {
    "local": {
      "base_url": "http://localhost:8080/v1",
      "models": { "qwen": { "model": "qwen3-27b" } }
    },
    "mock": {
      "provider": "mock",
      "models": { "echo": { "model": "echo" } }
    }
  }
}
```

`local` is any server that speaks the OpenAI chat API (llama.cpp, vLLM, a hosted service);
`http://localhost:8080/v1` is where llama.cpp's `llama-server` listens by default (vLLM's default
is port 8000). For a
hosted one, add `"api_key_env": "NAME_OF_YOUR_KEY_VARIABLE"` to the group: the config names the
variable and never holds the key. `mock` answers by echoing you. [Configuration](configuration.md)
has the rest.

Check the file. It prints nothing when it is sound, and one line per problem otherwise, with the
line and column of a JSON mistake.

```bash
tau config check
tau config check --show local:qwen
```

The second command shows each resolved value and the file it came from.

## Ask once

`tau -p` sends one message, waits for the model to finish, prints the answer on standard output
and exits. `-m` picks the model of a new session (the config's `default_model` is used without
it; with neither, the session has no model, and the run fails saying none is configured and that
`/model` sets one), `-n` names the session, and the session is kept, so `tau sessions` lists it.

```bash
tau -p -m mock:echo -n quickstart "hello from a script"
```

```text expect
mock: hello from a script
```

The words are the message. If standard input is not a terminal, what it holds follows them after a
blank line, so `git diff | tau -p "review this"` works. `tau -p` never waits on standard input
without saying so. A file, `/dev/null` or a pipe that has sent its data is read at once. A pipe
left open that sends nothing for three seconds (cron, ssh, a CI step) is given up on, when there are words: `tau` says
`tau: no standard input within 3 s: going on without it` on standard error and sends the words
alone. To wait for a slow producer, make `-` the first word: `slow-command | tau -p - review`
reads standard input to its end however long it takes, and `tau -p -` makes it the whole message.
A `-` anywhere else is an ordinary word (`tau -p what is 5 - 3`), and a terminal is never read. With no words at all, standard input is the only possible message and is waited for like `-`; after two seconds `tau` says so, and `</dev/null` skips it. Standard input that is not UTF-8 text is a usage error.
If the reader of standard output goes away (`tau -p ... | head -1`), `tau` stops quietly with
status 141; if standard output is closed it says so and exits 1. With a command, `tau -p "/review a.rs"`, standard input follows the command's text after a
blank line and is never part of its arguments ([What τ does for you](built-ins.md)).

Only the answer is on standard output, so `answer=$(tau -p "...")` holds it. The exit status says
how the run ended: `0` the model finished, `1` a failure (a bad config, a provider error, a
command that failed), `2` a usage error, `3` it stopped before finishing (a step limit, a hook
that halted it, a message that was refused) and `130` interrupted (a message the model had not begun to answer is taken back, so `-c` continues from before it); `143` and `129` mean SIGTERM and SIGHUP stopped it the same way. A second Ctrl+C leaves within 2 seconds, still ending what the session started (hook commands, MCP servers). Anything else it has to say
goes to standard error, one line each, starting `tau: `. `--verbose` adds a report of the
start (the session, the model, the config files, the extensions, the parts of the system prompt)
and a line per message the run adds.

`--json` prints the session's events instead, one JSON object per line, the same objects
[the wire](protocol.md) sends, after a `Welcome` line that holds the session's id.
`--set step_limit.limit=5` changes an option for this run only ([Configuration](configuration.md)).
A question an extension asks has no one to answer it under `-p`, so `tau -p` stops at it (exit 3)
unless a rule answers it (`--answer permissions=yes`) or declines it (`--decline permissions`).
A run that stops, or fails after the model spoke, still prints everything the model wrote in that
turn on standard output (under `--json`, in the last line's `partial`), so a reply that ends in a
question nobody answers is still shown. [Frontends](frontends.md#questions) explain questions.

## Chat

`tau` with no `-p` opens the terminal UI on a new session. `-m` picks the model of a new session,
`-c` continues the newest session of this directory, `--session ID` opens one, and a session a
`tau serve` holds is attached to, not refused. Standard input and output must be a terminal;
without one, `tau` says so and `tau -p` is the way to script it.

```bash skip
tau                          # your default model, a new session
tau -m mock:echo             # no server needed
tau -c --theme latte         # the newest session here, in the light theme
```

Type a message and press Enter: the reply streams in above the editor. What you type while the
model is busy waits above the editor until the next step takes it. Esc aborts the step. `/` alone
lists the commands, Tab completes them, and a command typed without its arguments asks for them in
a form. A question an extension asks (a permission, say) is a box above the editor with a button
for each answer; Esc declines it. Ctrl+Z on an empty editor puts your last message back in it to change and
send again (with text typed, it undoes); Ctrl+G shows the whole tree of the session; Ctrl+O and `tau -r` choose another session
to open, Ctrl+N starts a new one. Ctrl+Q leaves, and so does Ctrl+C twice. [The terminal UI](tui.md) has every key and screen.
[Frontends](frontends.md#the-terminal-ui) lists the keys.

From a checkout, `examples/chat.py` is a line-by-line chat over the same library, small enough to
read.

```bash skip
python examples/chat.py --model mock:echo
```

## Look at what you did

The commands below work on sessions on disk. The session `quickstart` is the one `tau -p` made
above; use your own session's id if you chatted instead.

`tau sessions` lists the sessions of the current directory, newest first: id, age, and your first
message or the name you gave. `--all` adds the directory; `--json` prints one object per line.

```bash
tau sessions
```

```text expect
<*>   now  quickstart
```

```bash
tau sessions --json
```

`tau export` writes a session as Markdown, to standard output or to `-o FILE`. A session is named
by its id, any unique start of the id, its name, or a path.

```bash
tau export quickstart | head -n 12
```

`tau context` shows what a new session in this directory would tell the model: the built-in base
text, any `--append-system-prompt` you give, and the `AGENTS.md` and `CLAUDE.md` files around the
directory, each with its size in bytes. `--show` prints the whole text.

```bash
tau context
tau context --show --append-system-prompt "Answer in one line." | tail -n 3
```

`tau ext list` shows every extension source and why it is on or off. Extensions add commands,
tools and hooks to a session; [Writing an extension](extensions.md) shows how. The built-in
`base_tools` is what gives the model `read`, `write`, `edit`, `grep`, `find` and `bash`.

```bash
tau ext list
```

## Serve a session

`tau serve` runs one session and lets other programs drive it over a Unix socket and over HTTP
on loopback: an editor extension, a web page, a script, a second window. `-d` runs it in the background and `--json` prints where to
find it.

```bash
tau serve -d --json --session quickstart
tau serve --stop --session quickstart
```

The first command prints one JSON object: the `socket` to connect to, the HTTP `url` and the
`token` it wants, the server's `pid`, the `session` and its working directory `cwd`. `--stop` ends the server. Connect from Python with
`RemoteClient` ([Writing a frontend](frontends.md#over-the-wire)), or from any language with
[the wire protocol](protocol.md).

## Where next

- [The model in ten minutes](model.md): what a session, a cursor and a step are.
- [Writing an extension](extensions.md) and [writing a frontend](frontends.md).
- [Configuration](configuration.md): layers, groups, project config and trust.
