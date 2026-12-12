"""Time `Tree.search` on a ~10k-node session built through the public API; check ValueError."""

import json
import random
import statistics
import time

import tau

WORDS = [f"w{i}" for i in range(2000)] + ["fox", "quick", "river"]
N = 10_000

rng = random.Random(7)
s = tau.Session.create(None, "You are a coding assistant.", 0)
tree = s.tree
nodes = [0]
for i in range(N):
    text = " ".join(rng.choice(WORDS) for _ in range(rng.randint(5, 40)))
    p = nodes[rng.randrange(max(0, len(nodes) - 50), len(nodes))]
    nodes.append(s.append(p, tau.Body.User(text), tau.Author.Core(), i))

queries = ["fox", "quick river", "fox quick river w1 w2 w3", "w10 w20", "nothingthere"]
t = time.perf_counter()
tree.search("fox")
first_ms = (time.perf_counter() - t) * 1000
out = {"nodes": len(nodes), "first_search_ms": first_ms, "queries": []}
for q in queries:
    ts = []
    for _ in range(300):
        t = time.perf_counter()
        r = tree.search(q, limit=5)
        ts.append((time.perf_counter() - t) * 1000)
    ts.sort()
    out["queries"].append(
        {
            "query": q,
            "hits": len(r),
            "p50_ms": statistics.median(ts),
            "p99_ms": ts[int(len(ts) * 0.99)],
        }
    )
refused = {}
for name, kw in {"k1=-1": {"k1": -1.0}, "b=2": {"b": 2.0}, "limit=0": {"limit": 0}}.items():
    try:
        tree.search("fox", **kw)
        refused[name] = "NOT REFUSED"
    except ValueError as e:
        refused[name] = f"ValueError: {e}"
out["refused"] = refused
print(json.dumps(out, indent=1))
