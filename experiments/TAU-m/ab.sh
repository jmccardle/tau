#!/usr/bin/env bash
# Before/after for TAU-m: search at 80e66bd8 (dense scores + full sort) vs this checkout (sparse + top-k heap).
# One command:  experiments/TAU-m/ab.sh            (N = 10000 50000 200000)
#               SIZES="1000 10000" experiments/TAU-m/ab.sh   (smoke)
# Check `uptime` first; timings taken under load are NOISY. Uses the TAU-a harness (search_scale.rs).
# Needs only cargo/git/python3. Builds into target-ab/ dirs, and a detached baseline worktree under $BASE_DIR.
set -euo pipefail
HERE=$(cd "$(dirname "$0")/../.." && pwd)
BASE_SHA=${BASE_SHA:-80e66bd87de312bd03ca36a73a03ef12ff9d7a13}
BASE_DIR=${BASE_DIR:-$HERE/../$(basename "$HERE")-ab-base}
SIZES=${SIZES:-10000 50000 200000}
CPUS=${CPUS:-0,1}
export CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-2}
EX=crates/tau-core/examples/search_scale.rs

[ -d "$BASE_DIR" ] || git -C "$HERE" worktree add --detach "$BASE_DIR" "$BASE_SHA"
mkdir -p "$BASE_DIR/crates/tau-core/examples" && cp "$HERE/$EX" "$BASE_DIR/$EX"
build() { (cd "$1" && CARGO_TARGET_DIR="$1/target-ab" cargo build -q --release -p tau-core --example search_scale); }
build "$BASE_DIR"; build "$HERE"
echo "loadavg: $(cut -d' ' -f1-3 /proc/loadavg)  (NOISY unless < 2)" >&2
run() { taskset -c "$CPUS" "$1/target-ab/release/examples/search_scale" $SIZES; }
OUT=${OUT:-$HERE/experiments/TAU-m}
run "$BASE_DIR" > "$OUT/before.jsonl"; run "$HERE" > "$OUT/after.jsonl"
python3 - "$OUT/before.jsonl" "$OUT/after.jsonl" <<'PY'
import json, sys
b = [json.loads(l) for l in open(sys.argv[1])]; a = [json.loads(l) for l in open(sys.argv[2])]
print("p50/p99 ms, before -> after   (NOISY unless loadavg < 2)")
for x, y in zip(b, a):
    print(f"N={x['nodes']}")
    for qx, qy in zip(x["queries"], y["queries"]):
        print(f"  {qx['class']:7} {qx['scope']:8} {qx['words']}w  {qx['p50_ms']:.3f}/{qx['p99_ms']:.3f} -> {qy['p50_ms']:.3f}/{qy['p99_ms']:.3f}  hits {qx['mean_hits']}={qy['mean_hits']}")
    print(f"  idle {x['idle_search_ms_p50']:.3f} -> {y['idle_search_ms_p50']:.3f}")
PY
