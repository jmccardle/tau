# τ (tau)

τ is an agent harness: it runs a conversation between you, a language model and tools (read,
write, edit, grep, find, bash), and keeps every session as a tree you can branch, continue and
share. A sans-IO Rust core holds the tree and the step algorithm; Python drives it, and is where
providers (any OpenAI-compatible server, Anthropic, Gemini), tools, hooks, extensions and the
terminal UI live.

**Status: 0.19 is a pre-release.** It is a ground-up rewrite of τ 0.15 (tag `v0.15.0`). Below
1.0, interfaces may change between minor versions.

## Install

τ needs Python 3.12 or later, on Linux (x86_64, aarch64) or macOS (arm64, x86_64). The package
is `ffwf-tau` and installs the `tau` command:

```bash
pip install 'ffwf-tau>=0.19'
```

Windows (x86_64) wheels are built too, but there τ is incomplete: the `bash` tool, projects
(`.tau/`) and path patterns in permission rules (`read:GLOB`; the bare `read` works) are not
available and say so when used. `tau serve` runs there on its HTTP edge alone (no Unix socket). Its test suite runs there with the tests of those skipped, each naming why.

`pip install 'ffwf-tau[tokens]'` adds local tokenizers (a second wheel, `ffwf-tau-tokens`).
`pip install 'ffwf-tau'` also installs the web client that `tau serve` serves at its URL (`--no-web` turns it off).
New in 0.19: code mode (the model writes a Python script over its tools), background jobs and bots, search by words (`recall`), a cursor's own model (`/cursor_model`), starting with no model, lifecycle hooks for extensions, and protocol 4; `code`, `jobs` and `recall` are off by default (`tau ext enable NAME`) ([0.19.0 release notes](https://github.com/jmccardle/tau/blob/master/docs/release-notes/0.19.0.md)).
New in 0.18: images in user messages, completion items and attributed notices (protocol 3), extension start and stop, command hooks, MCP tools, `/undo`, and built-in `fetch` and `search` ([0.18.0 release notes](https://github.com/jmccardle/tau/blob/master/docs/release-notes/0.18.0.md)); 0.18.1 draws the TUI's marks one cell wide in every font ([0.18.1 release notes](https://github.com/jmccardle/tau/blob/master/docs/release-notes/0.18.1.md)); 0.18.2 signs in to MCP servers with OAuth ([0.18.2 release notes](https://github.com/jmccardle/tau/blob/master/docs/release-notes/0.18.2.md)).
New in 0.17: the HTTP edge of `tau serve`, and images in tool results ([0.17.0 release notes](https://github.com/jmccardle/tau/blob/master/docs/release-notes/0.17.0.md)); 0.17.1 ships the web client ([0.17.1 release notes](https://github.com/jmccardle/tau/blob/master/docs/release-notes/0.17.1.md)); 0.17.2 fixes a TUI crash ([0.17.2 release notes](https://github.com/jmccardle/tau/blob/master/docs/release-notes/0.17.2.md)); 0.17.3 loads skills with YAML frontmatter ([0.17.3 release notes](https://github.com/jmccardle/tau/blob/master/docs/release-notes/0.17.3.md)).
Coming from 0.15? Read the [0.16.0 release notes](https://github.com/jmccardle/tau/blob/master/docs/release-notes/0.16.0.md) first: 0.16 is a
rewrite and does not read 0.15 sessions or load 0.15 extensions.

To build from a checkout instead, which needs a Rust toolchain:

```bash
git clone https://github.com/jmccardle/tau && cd tau
python3.12 -m venv .venv
.venv/bin/pip install -U 'pip>=25.1'      # --group needs pip 25.1
.venv/bin/pip install --group dev
VIRTUAL_ENV=$PWD/.venv .venv/bin/maturin develop --release
source .venv/bin/activate
```

## First run

τ keeps its config and sessions in `$TAU_HOME` (`~/.tau` unless you set it). Name your models in
`$TAU_HOME/config.json`. This one has a local OpenAI-compatible server, at the address where
llama.cpp's `llama-server` listens by default, and `mock`, which echoes you and needs no server:

```json
{
  "default_model": "local:qwen",
  "models": {
    "local": {
      "base_url": "http://localhost:8080/v1",
      "models": { "qwen": { "model": "qwen3" } }
    },
    "mock": { "provider": "mock", "models": { "echo": { "model": "echo" } } }
  }
}
```

```bash
tau config check                  # prints nothing when the config is sound
tau -p -m mock:echo "hello"       # one message, the answer on stdout: "mock: hello"
tau -p "what is in this directory?"   # the same, with the default model and the tools
tau                               # the terminal UI
```

For a hosted model, add `"api_key_env": "NAME_OF_YOUR_KEY_VARIABLE"` to its group: the config
names the variable and never holds the key. A server that cannot be reached is an error that
names it.

## Documentation

- [Guides](https://github.com/jmccardle/tau/blob/master/docs/guide/README.md): the quickstart,
  the terminal UI, the model in ten minutes, configuration, writing an extension, writing a
  frontend, and the wire protocol of `tau serve`.
- [Reference](https://github.com/jmccardle/tau/blob/master/docs/reference/README.md): every
  public name, generated from the docstrings.
- [Design](https://github.com/jmccardle/tau/tree/master/docs/design): the model, its invariants,
  and the decisions behind them.
- [Examples](https://github.com/jmccardle/tau/tree/master/examples): small programs on the
  library, a chat client of `tau serve` in Rust, and larger exploratory extensions.

## Contributing

`scripts/check.sh` is the whole gate, in the order CI runs it. The rules the code is held to
are in [`CLAUDE.md`](https://github.com/jmccardle/tau/blob/master/CLAUDE.md).

## License

MIT. See [LICENSE](https://github.com/jmccardle/tau/blob/master/LICENSE).
