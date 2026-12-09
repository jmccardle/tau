import json
import sys

r = json.loads(sys.stdin.read())
print(
    f"{r['mode']:>4} n={r['N']:<4} {r['per_step_ms']:7.2f} ms/step (median)"
    f"  min {1000 * r['min_s'] / r['N']:7.2f}  tau={r['tau']}"
)
