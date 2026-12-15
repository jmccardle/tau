#!/usr/bin/env bash
# The whole gate, in the order CI runs it. Local and CI run this same file.
#
#   scripts/check.sh             every build: the tests marked `release` are left out
#   scripts/check.sh --release   before a tag: those too (the stress and soak tests, the behavior
#                                suite over the HTTP edge and on an eager loop, the slow real-process tests)
#
# Requires the in-repo venv (.venv) with the dev group installed; see
# CLAUDE.md "Commands". Uses no tool from PATH except cargo and rust-code-analysis-cli (the ratchet; both
# in ~/.cargo/bin, installed by scripts/ci-toolchain.sh).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
RELEASE=0
case "${1:-}" in
"") ;;
--release) RELEASE=1 ;;
*)
    echo "usage: scripts/check.sh [--release]" >&2
    exit 2
    ;;
esac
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

# A check that reads only the checkout and the build runs beside the tests rather than before or
# after them: `beside NAME cmd...` starts it, `joined NAME` (after pytest) shows what it said and
# how long it took, and fails the gate if it failed.
declare -A BESIDE_PID BESIDE_OUT
BESIDE_DIR="$(mktemp -d)"
trap 'kill "${BESIDE_PID[@]}" 2>/dev/null || true; rm -rf "$BESIDE_DIR"' EXIT
beside() {
    local name="$1" out
    shift
    out="$(mktemp -p "$BESIDE_DIR")"
    (
        began=$SECONDS
        "$@" && status=0 || status=$?
        printf -- '-- %s: %ss, beside the tests\n' "$name" "$((SECONDS - began))"
        exit "$status"
    ) >"$out" 2>&1 &
    BESIDE_PID[$name]=$!
    BESIDE_OUT[$name]="$out"
}
joined() {
    printf '\n== %s\n' "$1"
    if wait "${BESIDE_PID[$1]}"; then
        cat "${BESIDE_OUT[$1]}"
    else
        cat "${BESIDE_OUT[$1]}" >&2
        echo "check.sh: $1 failed (output above)" >&2
        exit 1
    fi
}
stubtest() {
    "$PY" -m mypy.stubtest tau._core && "$PY" -m mypy.stubtest tau_tokens._core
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
step "core is IO-free"; "$PY" scripts/check_core_io.py
step "ruff";         "$BIN/ruff" check .
"$BIN/ruff" format --check .
step ""
# From here everything runs at once: the tests on every core, and beside them the checks that
# take one core each, and the diagrams.
beside "ratchet" "$PY" scripts/ratchet.py          # rule 7, Rust and Python; needs rust-code-analysis-cli, radon
beside "stubtest" stubtest
beside "pyright" "$BIN/pyright"
beside "api docs" "$PY" scripts/api_docs.py --check   # docs/api/surface.txt, docs/reference/, and _core.pyi's docstrings against the built module
beside "guide examples" "$PY" scripts/guide_examples.py   # every python and bash block in docs/guide runs, on a temporary TAU_HOME
# The diagrams record the behavior suite in one process, apart from everything here (their own
# build in target/diagrams, their own copy of the package). Their step, last, shows what they said.
beside "diagrams" scripts/diagrams.sh --check   # builds a feature-enabled core apart
# `-n auto` counts the host's cores; a container's CPU quota (cgroup v2 `cpu.max`, "quota period")
# may be fewer, and a worker per host core then starves every test of time. One per quota core.
CPU_MAX=/sys/fs/cgroup/cpu.max
if [ -z "${PYTEST_XDIST_AUTO_NUM_WORKERS:-}" ] && [ -r "$CPU_MAX" ] \
    && read -r QUOTA PERIOD <"$CPU_MAX" && [ "$QUOTA" != max ]; then
    export PYTEST_XDIST_AUTO_NUM_WORKERS=$(( QUOTA / PERIOD > 0 ? QUOTA / PERIOD : 1 ))
    echo "pytest: $PYTEST_XDIST_AUTO_NUM_WORKERS workers, the CPU quota ($QUOTA/$PERIOD)"
fi
# Every build leaves out the tests marked `release` (pyproject.toml's addopts); `--release` runs all.
step "pytest"
if [ "$RELEASE" = 1 ]; then
    "$PY" -m pytest -q -m "release or not release" tests
else
    "$PY" -m pytest -q tests
fi
step "wire coding";  "$PY" scripts/check_wire.py
step "wire schema";  "$PY" scripts/schema.py --check   # docs/protocol.schema.json is generated (D21 §8)
step "pyprintable";  "$PY" scripts/pyprintable.py --check --skip-other-version   # crates/tau-tokens/src/pyprintable.rs is generated from unicodedata; another Unicode version is reported, not compared
step "protocol guide"; "$PY" scripts/protocol_guide.py --check   # docs/guide/protocol.md is generated from the schema
step ""
joined "ratchet"
joined "stubtest"
joined "pyright"
joined "api docs"
joined "guide examples"
# Rule 6: the diagrams are documentation, not a test. This step runs and compares, and says so when
# they differ, but never fails the gate (diagrams.sh --check itself stays strict, for use elsewhere).
printf '\n== diagrams (advisory)\n'
if wait "${BESIDE_PID[diagrams]}"; then
    cat "${BESIDE_OUT[diagrams]}"
else
    cat "${BESIDE_OUT[diagrams]}" >&2
    echo "WARNING: the generated diagrams differ from docs/as-built/diagrams, or could not be recorded (output above);" >&2
    echo "WARNING: run scripts/diagrams.sh to refresh. This does not fail the gate." >&2
fi
printf '\n== the gate passed in %ss\n' "$SECONDS"
