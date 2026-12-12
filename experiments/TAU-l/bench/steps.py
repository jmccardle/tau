# From experiments/TAU-j/bench/steps.py (branch exp/TAU-j-perf), unchanged but for printing where
# `tau` was imported from.
import asyncio
import importlib
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

import tau
from tau import Part, Stop


def shout(text: str, times: int = 1) -> str:
    """Upper-case text."""
    return text.upper() * times


def main() -> None:
    root = Path(sys.argv[1])
    mode = sys.argv[2]
    n = int(sys.argv[3])
    reps = int(sys.argv[4])
    # The behavior suite's fakes live beside its tests, not in a package: reach them by path.
    sys.path.insert(0, str(root / "tests/behavior"))
    fakes = importlib.import_module("fakes")
    harness = importlib.import_module("harness")
    FakeProvider, Reply = fakes.FakeProvider, fakes.Reply
    Harness, say = harness.Harness, harness.say

    def tc(i):
        return Reply([Part.Call(f"c{i}", "shout", json.dumps({"text": "x"}))], Stop.Tools)

    async def run(tmp):
        exts = []
        if mode in ("cm", "jobs", "recall"):
            exts = [{"cm": tau.CodeMode, "jobs": tau.Jobs, "recall": tau.Recall}[mode]()]
        if mode in ("on", "script"):
            exts = [tau.CodeMode(), tau.Jobs(), tau.Recall()]
        if mode == "script":
            src = "\n".join(f"r{i} = shout(text='x')" for i in range(n))
            call = Part.Call("c0", "code", json.dumps({"source": src}))
            replies = [Reply([call], Stop.Tools), say("done")]
        else:
            replies = [tc(i) for i in range(n)] + [say("done")]
        h = await Harness.create(
            tmp, provider=FakeProvider(replies), tools=[shout], extensions=exts
        )
        t = time.perf_counter()
        await h.send("go")
        await h.settle()
        return time.perf_counter() - t

    ts = []
    for _ in range(reps):
        with tempfile.TemporaryDirectory() as d:
            ts.append(asyncio.run(run(Path(d))))
    median = statistics.median(ts)
    print(
        json.dumps(
            {
                "tree": root.name,
                "tau": tau.__file__,
                "mode": mode,
                "N": n,
                "median_s": median,
                "min_s": min(ts),
                "per_step_ms": 1000 * median / n,
                "runs": ts,
            }
        )
    )


main()
