#!/usr/bin/env bash
# The whole gate, in the order CI runs it. Local and CI run this same file.
#
# Requires the in-repo venv (.venv) with the dev group installed; see
# CLAUDE.md "Commands". Uses no tool from PATH except cargo and rust-code-analysis-cli (the ratchet; both
# in ~/.cargo/bin, installed by scripts/ci-toolchain.sh).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="${TAU_PY:-.venv/bin/python}"
if [ ! -x "$PY" ]; then
    echo "check.sh: $PY not found; create the venv first (CLAUDE.md, Commands)" >&2
    exit 1
fi
BIN="$(dirname "$PY")"
# PyO3 build scripts otherwise pick `python3` from PATH, which may be a
# different interpreter (or below the floor) for clippy and cargo test.
export PYO3_PYTHON="$(cd "$BIN" && pwd)/python"

export PATH="$HOME/.cargo/bin:$PATH"

# Each step says how long it took, and the gate its total: what is slow is seen, not guessed.
STEP=""
step() {
    [ -z "$STEP" ] || printf -- '-- %s: %ss\n' "$STEP" "$((SECONDS - STEP_BEGAN))"
    STEP="$*"
    STEP_BEGAN=$SECONDS
    [ -z "$STEP" ] || printf '\n== %s\n' "$STEP"
}

step "rustfmt";      cargo fmt --all --check
step "clippy";       cargo clippy --workspace --all-targets --locked -- -D warnings
step "cargo test";   cargo test --workspace --locked
# The tokenizer crate against real tokenizer files (D26 §7). The files are fetched, not checked
# in, so these tests are `#[ignore]`d and run here when the files are there. Without them the gate
# says so and goes on, unless TAU_TOKENS_FILES=require (CI), where their absence fails.
step "real tokenizers"
if "$PY" scripts/tokens_goldens.py present; then
    cargo test -p tau-tokens --test artifacts --locked -- --include-ignored
elif [ "${TAU_TOKENS_FILES:-}" = require ]; then
    echo "check.sh: TAU_TOKENS_FILES=require and the tokenizer files are absent" >&2
    exit 1
else
    echo "NOT RUN: the tests against real tokenizer files (Rust here, tests/tokens/test_artifacts.py in pytest)"
fi
# examples/ratatui is its own package (own lockfile, outside the workspace); pytest drives the
# binary (tests/serve/test_ratatui.py). It is built here, so pytest's fixture finds it fresh
# rather than compiling it on every core while the tests beside it run.
step "ratatui example"
cargo fmt --check --manifest-path examples/ratatui/Cargo.toml
cargo clippy --manifest-path examples/ratatui/Cargo.toml --all-targets --locked -- -D warnings
cargo test --manifest-path examples/ratatui/Cargo.toml --locked
cargo build --manifest-path examples/ratatui/Cargo.toml --locked
step "build";        VIRTUAL_ENV="$(cd "$BIN/.." && pwd)" "$BIN/maturin" develop --release --locked
# The second wheel, ffwf-tau-tokens (D26 §7.1): its own pyproject.toml, the same workspace and lockfile.
ABS_BIN="$(cd "$BIN" && pwd)"
(cd tokens && VIRTUAL_ENV="$(dirname "$ABS_BIN")" "$ABS_BIN/maturin" develop --release --locked)
step "tokens wheel"; "$PY" scripts/check_tokens_wheel.py   # D26 §7: tau-py has no tokenizer crate; one version; no C; tau-tokens does no IO
step "rules";        "$PY" scripts/check_rules.py
step "ratchet";      "$PY" scripts/ratchet.py          # rule 7, Rust and Python; needs rust-code-analysis-cli, radon
step "core is IO-free"; "$PY" scripts/check_core_io.py
step "stubtest";     "$PY" -m mypy.stubtest tau._core
"$PY" -m mypy.stubtest tau_tokens._core
step "ruff";         "$BIN/ruff" check .
"$BIN/ruff" format --check .
step "pyright";      "$BIN/pyright"
# The diagrams record the behavior suite in one process, apart from everything here (their own
# build in target/diagrams, their own copy of the package), and take as long as the tests do.
# They start now and run beside the tests; their step, last, waits for them and shows what they said.
DIAGRAMS="$(mktemp)"
trap 'kill "$DIAGRAMS_PID" 2>/dev/null || true; rm -f "$DIAGRAMS"' EXIT
scripts/diagrams.sh --check >"$DIAGRAMS" 2>&1 &   # builds a feature-enabled core apart
DIAGRAMS_PID=$!
# `-n auto` counts the host's cores; a container's CPU quota (cgroup v2 `cpu.max`, "quota period")
# may be fewer, and a worker per host core then starves every test of time. One per quota core.
CPU_MAX=/sys/fs/cgroup/cpu.max
if [ -z "${PYTEST_XDIST_AUTO_NUM_WORKERS:-}" ] && [ -r "$CPU_MAX" ] \
    && read -r QUOTA PERIOD <"$CPU_MAX" && [ "$QUOTA" != max ]; then
    export PYTEST_XDIST_AUTO_NUM_WORKERS=$(( QUOTA / PERIOD > 0 ? QUOTA / PERIOD : 1 ))
    echo "pytest: $PYTEST_XDIST_AUTO_NUM_WORKERS workers, the CPU quota ($QUOTA/$PERIOD)"
fi
step "pytest";       "$PY" -m pytest -q tests
step "wire coding";  "$PY" scripts/check_wire.py
step "wire schema";  "$PY" scripts/schema.py --check   # docs/protocol.schema.json is generated (D21 §8)
step "pyprintable";  "$PY" scripts/pyprintable.py --check --skip-other-version   # crates/tau-tokens/src/pyprintable.rs is generated from unicodedata; another Unicode version is reported, not compared
step "api docs";    "$PY" scripts/api_docs.py --check   # docs/api/surface.txt, docs/reference/, and _core.pyi's docstrings against the built module
step "protocol guide"; "$PY" scripts/protocol_guide.py --check   # docs/guide/protocol.md is generated from the schema
step "guide examples"; "$PY" scripts/guide_examples.py   # every python and bash block in docs/guide runs, on a temporary TAU_HOME
# Rule 6: the diagrams are documentation, not a test. This step runs and compares, and says so when
# they differ, but never fails the gate (diagrams.sh --check itself stays strict, for use elsewhere).
step "diagrams (advisory)"
if wait "$DIAGRAMS_PID"; then
    cat "$DIAGRAMS"
else
    cat "$DIAGRAMS" >&2
    echo "WARNING: the generated diagrams differ from docs/as-built/diagrams, or could not be recorded (output above);" >&2
    echo "WARNING: run scripts/diagrams.sh to refresh. This does not fail the gate." >&2
fi
step ""
printf '\n== the gate passed in %ss\n' "$SECONDS"
