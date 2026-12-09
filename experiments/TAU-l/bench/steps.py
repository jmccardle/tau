# From experiments/TAU-j/bench/steps.py (branch exp/TAU-j-perf), unchanged but for printing where `tau` was imported from.
import asyncio, json, sys, tempfile, time, statistics
from pathlib import Path
root = Path(sys.argv[1]); mode = sys.argv[2]; N = int(sys.argv[3]); reps = int(sys.argv[4])
sys.path.insert(0, str(root/"tests/behavior"))
from fakes import FakeProvider, FakeTool, Reply
from harness import Harness, say
import tau
from tau import Part, Stop

def shout(text: str, times: int = 1) -> str:
    """Upper-case text."""
    return text.upper() * times

def tc(i): return Reply([Part.Call(f"c{i}", "shout", json.dumps({"text": "x"}))], Stop.Tools)

async def run(tmp):
    exts = []
    if mode in ("cm","jobs","recall"):
        exts = [{"cm": tau.CodeMode, "jobs": tau.Jobs, "recall": tau.Recall}[mode]()]
    if mode in ("on", "script"):
        exts = [tau.CodeMode(), tau.Jobs(), tau.Recall()]
    if mode == "script":
        src = "\n".join(f"r{i} = shout(text='x')" for i in range(N))
        replies = [Reply([Part.Call("c0", "code", json.dumps({"source": src}))], Stop.Tools), say("done")]
    else:
        replies = [tc(i) for i in range(N)] + [say("done")]
    h = await Harness.create(tmp, provider=FakeProvider(replies), tools=[shout], extensions=exts)
    t = time.perf_counter()
    await h.send("go"); await h.settle()
    dt = time.perf_counter() - t
    return dt

ts = []
for _ in range(reps):
    with tempfile.TemporaryDirectory() as d:
        ts.append(asyncio.run(run(Path(d))))
print(json.dumps({"tree": root.name, "tau": tau.__file__, "mode": mode, "N": N, "median_s": statistics.median(ts), "min_s": min(ts), "per_step_ms": 1000*statistics.median(ts)/N, "runs": ts}))
