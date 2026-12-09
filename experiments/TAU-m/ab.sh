#!/usr/bin/env bash
# Three arms for TAU-m: baseline (80e66bd8: dense scores + full sort), hash (HashMap + top-k heap),
# dense (reusable dense scratch + touched list + top-k heap). The last two are one build of this
# checkout, selected at run time by TAU_SEARCH_ARM=hash|dense.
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
run() { taskset -c "$CPUS" env ${2:+TAU_SEARCH_ARM=$2} "$1/target-ab/release/examples/search_scale" $SIZES; }
OUT=${OUT:-$HERE/experiments/TAU-m}
run "$BASE_DIR" > "$OUT/base.jsonl"; run "$HERE" hash > "$OUT/hash.jsonl"; run "$HERE" dense > "$OUT/dense.jsonl"
python3 - "$OUT/base.jsonl" "$OUT/hash.jsonl" "$OUT/dense.jsonl" <<'PY'
import json, sys
arms = [[json.loads(l) for l in open(f)] for f in sys.argv[1:]]
print("p50/p99 ms: base | hash | dense   (NOISY unless loadavg < 2)")
for rows in zip(*arms):
    print(f"N={rows[0]['nodes']}")
    for qs in zip(*(r["queries"] for r in rows)):
        cells = " | ".join(f"{q['p50_ms']:.3f}/{q['p99_ms']:.3f}" for q in qs)
        same = len({q["mean_hits"] for q in qs}) == 1
        print(f"  {qs[0]['class']:7} {qs[0]['scope']:8} {qs[0]['words']}w  {cells}" + ("" if same else "  HITS DIFFER"))
    print("  idle " + " | ".join(f"{r['idle_search_ms_p50']:.3f}" for r in rows))
PY
