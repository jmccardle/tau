# Search performance, release/0.19.0 (TAU-m dense scoring + TAU-n validation)

Date 2026-12-12. Merged build: release mode, same harness as TAU-m (`crates/tau-core/examples/search_scale.rs`).

## Load: NOT quiet
`uptime` before: load average 5.59 (1 min), 10.80 (5 min); after: 5.43. 8 cores. Two other python
processes were each using about 100% of a core (not ours), the TAU-m recording was taken at load 1.3-1.8.
The numbers below are NOISY. Two runs on different core pairs agree with each other (`merged.jsonl`
pinned to cores 2,3; `merged-run2.jsonl` to 4,5), but neither is a quiet-window run.

## Commands
```
cargo build --release -p tau-core --example search_scale
taskset -c 2,3 target/release/examples/search_scale 10000 50000 200000 > experiments/release-0.19.0/merged.jsonl
taskset -c 4,5 target/release/examples/search_scale 10000 50000 200000 > experiments/release-0.19.0/merged-run2.jsonl
.venv/bin/python experiments/release-0.19.0/py_search.py > experiments/release-0.19.0/py_search.json
```
Baselines: `experiments/TAU-m/quiet-2026-12-09/{base,dense}.jsonl`.

## Rust: p50/p99 ms, base (before TAU-m) | TAU-m alone | merged (run 1)
```
N=10000  index build ms: 483 | 449 | 736   (run 2: 731)
  typical session 1w  0.014/0.168 | 0.004/0.057 | 0.006/0.076
  typical session 3w  0.059/0.223 | 0.023/0.091 | 0.032/0.128
  typical session 6w  0.108/0.266 | 0.050/0.134 | 0.073/0.239
  typical history 1w  0.014/0.181 | 0.005/0.061 | 0.006/0.084
  typical history 3w  0.061/0.226 | 0.024/0.088 | 0.035/0.153
  typical history 6w  0.112/0.267 | 0.055/0.139 | 0.089/0.222
  common  session 1w  0.268/0.359 | 0.093/0.140 | 0.154/0.355
  idle search p50     0.009 | 0.000 | 0.000
N=50000  index build ms: 2314 | 2202 | 3124   (run 2: 3312)
  typical session 1w  0.064/0.837 | 0.014/0.257 | 0.020/0.306
  typical session 3w  0.285/1.191 | 0.098/0.468 | 0.132/0.632
  typical session 6w  0.582/1.368 | 0.249/0.760 | 0.317/1.009
  typical history 1w  0.066/1.036 | 0.015/0.322 | 0.020/0.407
  typical history 3w  0.312/1.263 | 0.106/0.496 | 0.135/0.624
  typical history 6w  0.538/1.332 | 0.223/0.661 | 0.282/0.905
  common  session 1w  1.414/2.011 | 0.469/0.718 | 0.679/1.618
  idle search p50     0.041 | 0.000 | 0.000
N=200000 index build ms: 8949 | 8784 | 13110  (run 2: 15740)
  typical session 1w  0.298/3.428 | 0.053/1.011 | 0.069/1.682
  typical session 3w  1.349/5.516 | 0.464/2.069 | 0.674/2.780
  typical session 6w  2.591/5.678 | 1.130/2.757 | 1.692/5.343
  typical history 1w  0.407/4.558 | 0.101/1.340 | 0.136/2.074
  typical history 3w  1.130/4.167 | 0.389/1.268 | 0.523/1.717
  typical history 6w  2.506/6.141 | 0.997/3.183 | 1.456/4.597
  common  session 1w  5.991/8.610 | 1.927/3.172 | 2.673/4.843
  idle search p50     0.178 | 0.000 | 0.000
```
Mean hit counts equal base at every cell.

Reading: the merged build keeps most of TAU-m's gain over base (p50 about 1.5x to 4.5x faster than base;
idle search is still free) but is about 1.2x to 1.5x slower than TAU-m alone, and index build is about
1.5x slower than either. Under this load that gap is within what noise could do for the query
cells, but the build slowdown repeated in both runs (736/731, 3124/3312, 13110/15740 ms). Not
explained: the merged tree also carries the cursor-reference changes under it, which TAU-m's recording
did not, and validation itself is a few comparisons per call. A quiet-window re-run, with TAU-m's branch
rebuilt in this same environment as a control, would settle it.

## Python (`Tree.search`, 10,001 nodes built with `Session.create` / `Session.append`)
First search (builds the index): 77 ms. Later searches, limit 5, 300 each (ms, p50 / p99):
`fox` 0.0065/0.0097; `quick river` 0.0115/0.0146; 6 words 0.031/0.044; `w10 w20` 0.0108/0.0165;
no-match 0.0012/0.0015. Random text from a 2005-word vocabulary, so these are not comparable to the
Rust classes. Invalid arguments raise `ValueError`:
```
k1=-1   -> k1 must be finite and at least 0, not -1.0
b=2     -> b must be from 0 to 1, not 2.0
limit=0 -> limit must be 1 or more, not 0
```
