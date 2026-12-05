"""`bash`: output, exit codes, timeout, and a real abort of the whole process group."""

import sys

import pytest

if sys.platform == "win32":
    pytest.skip(
        "Windows: the bash tool does not run there (not ported; see docs/plan.md)",
        allow_module_level=True,
    )

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from calls import call, err, ok
from proctable import alive, commands

from tau import BashTool, Outcome, base_tools


def test_the_tool_describes_itself() -> None:
    tool = BashTool()
    assert tool.name == "bash"
    assert tool.parameters["required"] == ["command"]
    assert "30000" in tool.description
    assert "terminated" in tool.description
    assert "no process outlives a call" in tool.description


@pytest.mark.parametrize("name", ["read", "write", "grep"])
def test_the_file_tools_say_the_working_directory_is_a_default_not_a_sandbox(name: str) -> None:
    tool = {t.name: t for t in base_tools()}[name]
    assert "not a sandbox" in tool.description


def test_output_arrives_interleaved_in_the_working_directory(tmp_path: Path) -> None:
    tool = BashTool(tmp_path)
    out = ok(call(tool, command="echo out1; echo err1 >&2; echo out2; pwd"))
    assert out == f"out1\nerr1\nout2\n{tmp_path.resolve()}\n"


def test_stdin_is_closed(tmp_path: Path) -> None:
    assert ok(call(BashTool(tmp_path), command="cat | wc -c")).strip() == "0"


def test_a_nonzero_exit_is_an_error_that_ends_with_the_code(tmp_path: Path) -> None:
    out = call(BashTool(tmp_path), command="echo about to fail; exit 7")
    assert out == Outcome.Err("about to fail\n\ncommand exited with code 7")
    assert err(call(BashTool(tmp_path), command="exit 3")) == "command exited with code 3"


def test_a_command_killed_by_a_signal_names_it(tmp_path: Path) -> None:
    assert err(call(BashTool(tmp_path), command="kill -TERM $$")) == "command killed by signal 15"


def test_bad_calls_are_outcomes(tmp_path: Path) -> None:
    tool = BashTool(tmp_path)
    assert "missing field `command`" in err(call(tool))
    assert "must not be empty" in err(call(tool, command="   "))
    assert "`timeout` must be at least 1 ms" in err(call(tool, command="true", timeout=0))
    assert "unknown field" in err(call(tool, command="true", cwd="/"))


def test_constructor_arguments_are_checked(tmp_path: Path) -> None:
    with pytest.raises(NotADirectoryError):
        BashTool(tmp_path / "nope")
    with pytest.raises(ValueError, match="timeout"):
        BashTool(tmp_path, timeout_ms=0)
    with pytest.raises(ValueError, match="output limit"):
        BashTool(tmp_path, max_output=0)


def test_a_timeout_kills_the_command_and_what_it_started(tmp_path: Path) -> None:
    tool = BashTool(tmp_path)
    started = time.monotonic()
    out = call(tool, command="echo before; sleep 300 & echo $! > child.pid; wait", timeout=300)
    assert time.monotonic() - started < 10
    assert out == Outcome.Err("before\n\ncommand timed out after 300 ms and was terminated")
    assert gone(int((tmp_path / "child.pid").read_text()))


def test_the_constructor_sets_the_default_timeout(tmp_path: Path) -> None:
    tool = BashTool(tmp_path, timeout_ms=200)
    assert "default 200" in tool.description
    assert "timed out after 200 ms" in err(call(tool, command="sleep 300"))


def test_what_the_shell_leaves_running_is_killed_when_it_ends(tmp_path: Path) -> None:
    ok(call(BashTool(tmp_path), command="sleep 300 & echo $! > child.pid"))
    assert gone(int((tmp_path / "child.pid").read_text()))


def test_cancelling_the_call_kills_the_process_group(tmp_path: Path) -> None:
    """The abort: a long `sleep` (and the shell and a background child) is gone afterwards."""
    pids = tmp_path / "pids"

    async def scenario() -> tuple[float, list[int]]:
        tool = BashTool(tmp_path)
        command = f"echo $$ > {pids}; sleep 300 & echo $! >> {pids}; sleep 300; echo unreachable"
        running = asyncio.create_task(tool.call(json.dumps({"command": command})))
        deadline = time.monotonic() + 10
        while not pids.exists() or len(pids.read_text().split()) < 2:
            assert time.monotonic() < deadline, "the command never started"
            await asyncio.sleep(0.01)
        pid_list = [int(p) for p in pids.read_text().split()]
        assert all(alive(p) for p in pid_list)
        started = time.monotonic()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        return time.monotonic() - started, pid_list

    elapsed, pid_list = asyncio.run(scenario())
    assert elapsed < 5, "cancel waited for the sleep instead of killing it"
    assert len(pid_list) == 2
    assert all(gone(p) for p in pid_list), "a process of the command survived the cancel"


def test_calls_run_in_parallel_and_do_not_block_the_event_loop(tmp_path: Path) -> None:
    """A rendezvous, not a stopwatch: each command marks that it started, then waits for `go`,
    which the test makes, from the event loop, only once all eight have started. Calls run one
    after another never get there (the first waits for a `go` that needs the eighth), and neither
    does a call that blocks the loop (the test's own task never runs to make `go`)."""
    calls = 8

    async def scenario() -> list[Outcome]:
        tool = BashTool(tmp_path)
        command = 'touch "started.$1"; until [ -e go ]; do sleep 0.01; done; echo done'
        running = asyncio.gather(
            *(tool.call(json.dumps({"command": f"set -- {i}; {command}"})) for i in range(calls))
        )

        async def all_started() -> None:
            while len(list(tmp_path.glob("started.*"))) < calls:
                assert not running.done(), "a call ended before the others started"
                await asyncio.sleep(0.01)

        # A bound on a hang, not a measure: the rendezvous takes milliseconds.
        try:
            await asyncio.wait_for(all_started(), timeout=60)
        except TimeoutError:
            started = sorted(p.name for p in tmp_path.glob("started.*"))
            running.cancel()  # each call aborted ends its process group
            with contextlib.suppress(asyncio.CancelledError):
                await running
            raise AssertionError(f"the calls did not all run at once; started: {started}") from None
        (tmp_path / "go").touch()
        return list(await running)

    outcomes = asyncio.run(scenario())
    assert outcomes == [Outcome.Ok("done\n")] * calls


def gone(pid: int, within: float = 3.0) -> bool:
    deadline = time.monotonic() + within
    while alive(pid):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


EXAMPLES = Path(__file__).resolve().parents[2] / "examples"

DIES_WITH_THE_SIGNAL = """
import asyncio, json, sys
sys.path.insert(0, sys.argv[1])
from common import run_until_signalled
from tau import BashTool

async def main():
    command = json.dumps({"command": sys.argv[4] + "sleep " + sys.argv[2], "timeout": 600_000})
    await BashTool(sys.argv[3], kill_grace_ms=1500).call(command)

run_until_signalled(main())
"""


DIES_WITH_ASYNCIO_RUN = """
import asyncio, json, sys
from tau import BashTool

async def main():
    command = json.dumps({"command": sys.argv[4] + "sleep " + sys.argv[2], "timeout": 600_000})
    await BashTool(sys.argv[3], kill_grace_ms=1500).call(command)

asyncio.run(main())
"""


def state(pid: int) -> str:
    """What the kernel says of a process (`/proc/<pid>/stat`: its state, parent and session), for
    a failure to show; where there is no `/proc`, or the process has gone since, that instead."""
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").strip()
    except OSError as e:
        return f"no stat: {e}"


def running(argument: str) -> list[int]:
    """The live `sleep <argument>` processes, found by their command line."""
    return [pid for pid, args in commands().items() if args == ["sleep", argument]]


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP])
def test_a_program_killed_by_sigterm_or_sighup_leaves_no_command_running(
    tmp_path: Path, number: signal.Signals
) -> None:
    """The program installs the handlers `run_until_signalled` installs: the signal cancels
    the call, which kills the command's session. The sleep's duration is unique to this run."""
    duration = f"{1000 + number}.{os.getpid()}"
    program = subprocess.Popen(
        [sys.executable, "-c", DIES_WITH_THE_SIGNAL, str(EXAMPLES), duration, str(tmp_path), ""]
    )
    try:
        deadline = time.monotonic() + 10
        while not running(duration):
            assert time.monotonic() < deadline, "the command never started"
            time.sleep(0.02)
        program.send_signal(number)
        assert program.wait(timeout=10) == 128 + number
        deadline = time.monotonic() + 5
        while running(duration):
            assert time.monotonic() < deadline, "the sleep outlived the program"
            time.sleep(0.02)
    finally:
        program.kill()
        for pid in running(duration):
            os.kill(pid, signal.SIGKILL)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (signal.SIGTERM, signal.SIGTERM),
        (signal.SIGHUP, signal.SIGTERM),
        (signal.SIGINT, signal.SIGINT),
    ],
)
def test_a_second_signal_in_the_grace_period_still_leaves_no_command_running(
    tmp_path: Path, first: signal.Signals, second: signal.Signals
) -> None:
    """A command that ignores SIGTERM lives until the grace period ends and SIGKILL; a second
    cancellation arriving meanwhile does not end the wait."""
    duration = f"{2000 + first}.{os.getpid()}"
    # SIGINT is asyncio.run's own: the first cancels main, the second raises KeyboardInterrupt
    # and asyncio.run cancels every task on the way out.
    source = DIES_WITH_ASYNCIO_RUN if first == signal.SIGINT else DIES_WITH_THE_SIGNAL
    program = subprocess.Popen(
        [
            sys.executable,
            "-c",
            source,
            str(EXAMPLES),
            duration,
            str(tmp_path),
            "trap '' TERM; ",
        ]
    )
    try:
        deadline = time.monotonic() + 10
        while not running(duration):
            assert time.monotonic() < deadline, "the command never started"
            time.sleep(0.02)
        program.send_signal(first)
        time.sleep(0.4)
        assert running(duration), "the command should still be inside its grace period"
        program.send_signal(second)
        status = program.wait(timeout=10)
        assert status in (128 + first, -first, 1 if first == signal.SIGINT else 128 + first)
        left = {pid: state(pid) for pid in running(duration)}
        assert not left, f"the program left before the command was dead: {left}"
    finally:
        program.kill()
        for pid in running(duration):
            os.kill(pid, signal.SIGKILL)
