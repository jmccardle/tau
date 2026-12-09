#!/usr/bin/env bash
# Per-step cost with CodeMode() on, before (8dbe0c4) and after (this checkout), at n = 100/200/400/800.
#   experiments/TAU-l/bench/compare.sh            # full run
#   REPS=3 NS="100 200" experiments/TAU-l/bench/compare.sh     # smoke
# Needs a venv with this checkout built (`maturin develop --release`); run it with that venv active.
# The Rust core is the same on both sides (checked), so the baseline is 8dbe0c4's python/ and
# tests/behavior with this checkout's compiled _core: no second build. Two cores, runs interleaved.
set -euo pipefail
BASE_SHA=8dbe0c4482cfc950b1f2fe7168743057fab20951
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(git -C "$HERE" rev-parse --show-toplevel)
REPS=${REPS:-7}
NS=${NS:-"100 200 400 800"}
MODES=${MODES:-cm}
CORES=${CORES:-0-1}
BASE=${BASE_DIR:-${TMPDIR:-/tmp}/tau-l-base-${BASE_SHA:0:7}}

if ! git -C "$ROOT" diff --quiet "$BASE_SHA" HEAD -- crates Cargo.toml Cargo.lock; then
  echo "crates changed since $BASE_SHA: the baseline would need its own build" >&2; exit 1
fi
rm -rf "$BASE"; mkdir -p "$BASE"
git -C "$ROOT" archive "$BASE_SHA" python tests/behavior | tar -x -C "$BASE"
cp "$ROOT"/python/tau/_core*.so "$BASE/python/tau/"

echo "NOISY if the machine is loaded: load average $(cut -d' ' -f1-3 /proc/loadavg), cores $CORES"
for n in $NS; do
  for mode in $MODES; do
    for side in "before:$BASE" "after:$ROOT"; do
      label=${side%%:*}; dir=${side#*:}
      printf '%s ' "$label"
      PYTHONPATH="$dir/python" taskset -c "$CORES" python "$HERE/steps.py" "$dir" "$mode" "$n" "$REPS" |
        python "$HERE/fmt.py"
    done
  done
done
