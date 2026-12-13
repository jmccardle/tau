"""What only Python can check about the base tools: a thread per call, memory held by the
binding, and asyncio cancellation. Everything else is tested in crates/tau-tools."""

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from calls import call, err, ok
from proctable import LEAVE, commands

from tau import BashTool, GrepTool, Outcome


def end(pid: int) -> None:
    subprocess.run(["kill", str(pid)], check=False)


# bash: a process that left the group

NO_BASH = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows: the bash tool is not ported (README)"
)


HELD = "30.25"  # the command's own `sleep`, a length no other test's has


@NO_BASH
def test_cancelling_while_a_process_outside_the_group_holds_the_pipe(tmp_path: Path) -> None:
    async def scenario() -> float:
        tool = BashTool(tmp_path)
        command = f"{LEAVE} sleep {HELD}"
        running = asyncio.create_task(tool.call(json.dumps({"command": command})))
        # The process that left holds the pipe, and the command has gone on to its own `sleep`.
        while not (tmp_path / "pid").exists() or ["sleep", HELD] not in commands().values():
            await asyncio.sleep(0.01)
        started = time.monotonic()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        return time.monotonic() - started

    assert asyncio.run(scenario()) < 5
    end(int((tmp_path / "pid").read_text()))


@NO_BASH
def test_a_timeout_over_the_maximum_is_an_error_naming_it(tmp_path: Path) -> None:
    tool = BashTool(tmp_path, timeout_ms=500, max_timeout_ms=1000)
    assert err(call(tool, command="true", timeout=1001)) == (
        "`timeout` of 1001 ms is over the maximum of 1000 ms"
    )
    assert ok(call(tool, command="true", timeout=1000)) == ""
    assert "at most 1000" in tool.description
    with pytest.raises(ValueError, match="over the maximum"):
        BashTool(tmp_path, timeout_ms=2000, max_timeout_ms=1000)


@NO_BASH
@pytest.mark.parametrize("calls", [40, pytest.param(100, marks=pytest.mark.release)])
def test_each_call_has_its_own_thread(tmp_path: Path, calls: int) -> None:
    """Each command waits until all the calls are running at once: with fewer threads than
    that, none could finish. The pool of asyncio's default executor holds at most 32, so 40
    on every build already needs a thread per call; 100 before a release."""
    barrier = (
        "mkdir -p here; touch here/$$; "
        f"until f=(here/*); [ ${{#f[@]}} -ge {calls} ]; do sleep 0.05; done; echo together"
    )

    async def scenario() -> list[Outcome]:
        tool = BashTool(tmp_path)
        # The tool's timeout is only a hang guard here (pytest-timeout is the test's own): its
        # maximum, ten minutes. 60 s fired on a slow runner starting 100 shells.
        running = [
            tool.call(json.dumps({"command": barrier, "timeout": 600_000})) for _ in range(calls)
        ]
        return list(await asyncio.gather(*running))

    assert asyncio.run(scenario()) == [Outcome.Ok("together\n")] * calls


MEASURE = """
import asyncio, json, resource, sys
from tau import ReadTool
tool = ReadTool(sys.argv[1])
before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
out = asyncio.run(tool.call(json.dumps({"path": "one.txt"})))
after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
# ru_maxrss is KiB on Linux, bytes on macOS
unit = 1024 * 1024 if sys.platform == "darwin" else 1024
print((after - before) // unit, "line 1 is cut at byte" in out.value)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows: no resource module (ru_maxrss)")
def test_a_file_of_one_enormous_line_is_not_held_in_memory(tmp_path: Path) -> None:
    """Measured in a fresh process, so the baseline is not the test run's own peak."""
    with (tmp_path / "one.txt").open("wb") as f:
        for _ in range(200):
            f.write(b"x" * 1_000_000)
    done = subprocess.run(
        [sys.executable, "-c", MEASURE, str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    grown_mb, cut = done.stdout.split()
    assert int(grown_mb) < 50, done.stdout
    assert cut == "True"


@pytest.mark.parametrize("dirs", [10, pytest.param(50, marks=pytest.mark.release)])
def test_cancelling_a_grep_over_a_big_tree_returns_promptly(tmp_path: Path, dirs: int) -> None:
    """2 000 files on every build, 10 000 before a release."""
    for d in range(dirs):
        sub = tmp_path / f"d{d}"
        sub.mkdir()
        for f in range(200):
            (sub / f"f{f}.txt").write_text("nothing here\n" * 10)

    async def scenario() -> float:
        tool = GrepTool(tmp_path)
        running = asyncio.create_task(tool.call(json.dumps({"pattern": "zzz"})))
        await asyncio.sleep(0)
        started = time.monotonic()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        return time.monotonic() - started

    assert asyncio.run(scenario()) < 2


def running(marker: str) -> bool:
    """Whether a live process has `marker` in its command line (its arguments, NUL after each)."""
    return any(marker in "".join(f"{arg}\0" for arg in args) for args in commands().values())


@NO_BASH
@pytest.mark.parametrize("tries", [5, pytest.param(20, marks=pytest.mark.release)])
def test_cancelling_right_after_the_call_starts_always_ends_the_command(
    tmp_path: Path, tries: int
) -> None:
    """A race: five tries on every build, twenty before a release."""

    async def scenario() -> float:
        tool = BashTool(tmp_path)
        started = time.monotonic()
        for _ in range(tries):
            task = asyncio.create_task(tool.call(json.dumps({"command": "sleep 31.9"})))
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        return time.monotonic() - started

    assert asyncio.run(scenario()) < 30
    assert not running("sleep\x0031.9")
