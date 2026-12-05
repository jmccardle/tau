"""`tau serve` (D21 section 9) as a person or a program uses it: the foreground server, `-d` and its
record, `--stop`, `--schema`. The servers are real processes with a mock model, started in a
throwaway TAU_HOME under a short directory and killed when the test is over. On Windows the server
listens on its HTTP edge alone, clients dial what the record names, and a clean stop is Ctrl+Break
to the server's process group where Unix sends SIGTERM."""

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from proctable import (
    alive,
    first_line,
    interpreter,
    kill,
    own_console,
    signal_to,
    with_argument,
)
from world import Result, World, tau

from tau import (
    PROTOCOL,
    Commands,
    CursorView,
    Event,
    RemoteClient,
    Session,
    list_sessions,
)

MOCK = {"default_model": "m", "models": {"m": {"model": "m", "provider": "mock"}}}
OLD = "20261030-091502-1c2d3e"
REPO = Path(__file__).resolve().parents[2]
SCHEMA = REPO / "docs" / "protocol.schema.json"
WINDOWS = sys.platform == "win32"
posix_only = pytest.mark.skipif(WINDOWS, reason="Windows: no Unix socket (D29: the edge alone)")
CLEAN_STOPS = (
    [signal.CTRL_BREAK_EVENT] if sys.platform == "win32" else [signal.SIGTERM, signal.SIGINT]
)
"""What stops a foreground server cleanly (on Windows, Ctrl+Break to its process group)."""


@pytest.fixture
def home(served: World) -> World:
    served.user_config(MOCK)
    return served


def work(world: World) -> Path:
    return world.home / "work"


def serve(world: World, *argv: str) -> Result:
    return tau(world, "serve", *argv, cwd=work(world))


def record_of(result: Result) -> dict[str, object]:
    """The one JSON object `--json` printed."""
    (line,) = result.out.splitlines()
    return json.loads(line)


def existing(world: World) -> Path:
    """A session in the project, by hand: it is not deleted when its server stops unused."""
    return world.session(OLD, cwd=work(world))


def wait_gone(pid: int, seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while alive(pid):
        assert time.monotonic() < deadline, f"process {pid} is still running"
        time.sleep(0.02)


async def dial(record: dict[str, object], client: str) -> RemoteClient:
    """A client of the server `record` names: over its socket if it has one, else its edge."""
    if "socket" in record:
        return await RemoteClient.connect(str(record["socket"]), client)
    return await RemoteClient.connect_http(str(record["url"]), str(record["token"]), client)


async def welcome_of(record: dict[str, object]) -> object:
    async with await dial(record, "test:probe") as client:
        return client.welcome


# --schema


def test_the_schema_is_what_the_checked_in_file_holds(home: World) -> None:
    result = serve(home, "--schema")
    assert result.code == 0
    assert result.out == SCHEMA.read_text(encoding="utf-8")
    assert json.loads(result.out)["x-protocol"] == PROTOCOL
    with pytest.raises(SystemExit) as usage:
        serve(home, "--schema", "-d")
    assert usage.value.code == 2, "one thing at a time"


# -d


def test_d_starts_a_server_and_prints_its_record(home: World) -> None:
    result = serve(home, "-d", "--json", "--session", existing(home).name)
    assert result.code == 0, result.err
    record = record_of(result)
    assert record["started"] is True
    assert record["session"] == OLD
    assert record["cwd"] == str(work(home).resolve())
    assert record["protocol"] == PROTOCOL
    assert isinstance(record["pid"], int)
    serve_dir = home.tau / "serve"
    if WINDOWS:  # the access list is checked (test_a_serve_directory_others_may_use_is_refused)
        assert "socket" not in record
    else:
        assert (serve_dir.stat().st_mode & 0o777) == 0o700
        assert record["socket"] == str(serve_dir / f"{OLD}.sock")
    assert record["log"] == str(serve_dir / f"{OLD}.log")
    assert json.loads((serve_dir / f"{OLD}.json").read_text(encoding="utf-8")) == {
        k: v for k, v in record.items() if k != "started"
    }, "the record file is the same object, without `started`"
    welcome = asyncio.run(welcome_of(record))
    assert (welcome.pid, welcome.session) == (record["pid"], OLD)  # type: ignore[attr-defined]


def test_d_prints_a_human_line_without_json(home: World) -> None:
    result = serve(home, "-d", "--session", existing(home).name)
    assert result.code == 0, result.err
    assert result.out.startswith(f"started {OLD} on ")
    again = serve(home, "-d", "--session", OLD)
    assert again.out.startswith(f"already serving {OLD} on ")


def test_d_again_prints_the_same_record_and_starts_nothing(home: World) -> None:
    first = record_of(serve(home, "-d", "--json", "--session", existing(home).name))
    second = record_of(serve(home, "-d", "--json", "--session", OLD))
    assert second["started"] is False
    assert {k: v for k, v in second.items() if k != "started"} == {
        k: v for k, v in first.items() if k != "started"
    }
    assert [s.id for s in list_sessions(home.tau / "sessions")] == [OLD]


def test_a_new_session_each_time_when_none_is_named(home: World) -> None:
    one = record_of(serve(home, "-d", "--json"))
    two = record_of(serve(home, "-d", "--json"))
    assert (one["started"], two["started"]) == (True, True)
    assert one["session"] != two["session"]
    assert one["pid"] != two["pid"]


def test_two_d_at_once_start_one_server_and_both_print_it(home: World) -> None:
    existing(home)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: serve(home, "-d", "--json", "--session", OLD), range(2)))
    assert [r.code for r in results] == [0, 0], [(r.out, r.err) for r in results]
    records = [record_of(r) for r in results]
    assert records[0]["pid"] == records[1]["pid"], "the loser prints the winner's record"
    assert sorted(bool(r["started"]) for r in records) == [False, True]


def test_a_record_whose_socket_does_not_answer_is_stale_and_replaced(home: World) -> None:
    dead = record_of(serve(home, "-d", "--json", "--session", existing(home).name))
    pid = dead["pid"]
    assert isinstance(pid, int)
    kill(pid)  # a crash: no cleanup, the record stays
    wait_gone(pid)
    assert (home.tau / "serve" / f"{OLD}.json").exists()
    fresh = record_of(serve(home, "-d", "--json", "--session", OLD))
    assert fresh.get("started") is True, fresh
    assert fresh["pid"] != pid


def test_a_session_held_by_a_process_that_is_no_server_fails_leased(home: World) -> None:
    """No other `-d` waits for a server of it, so no record will come: the child's `Leased` is
    the answer, without waiting for one."""
    path = existing(home)
    held = Session.load(path)  # a lease, and no socket
    try:
        result = serve(home, "-d", "--json", "--session", OLD)
    finally:
        held.close()
    assert result.code == 1
    error = record_of(result)["error"]
    assert isinstance(error, dict)
    assert error["type"] == "Leased"
    assert OLD in error["message"]
    assert f"tau --fork {OLD}" in error["message"]
    assert not (home.tau / "serve" / f"{OLD}.json").exists()


# -d and a holder: the holder's starting mark (D21 section 9)

SETTLES = 60.0
"""How long a `-d` that should have its answer may run before the test calls it stuck: a bound on
failure, never a wait the test needs."""


def wait_until(holds: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + SETTLES
    while not holds():
        assert time.monotonic() < deadline, f"{what} never happened"
        time.sleep(0.02)


def detach(world: World) -> subprocess.Popen[str]:
    """`tau serve -d --json --session OLD`, a process of its own: one that never answers is
    killed by `settled`, not left to hang the run."""
    return start_foreground(world, "-d", "--json", "--session", OLD)


def settled(process: subprocess.Popen[str]) -> tuple[int, dict[str, object]]:
    """The exit status of a `-d` and the one JSON object it printed."""
    try:
        out, err = process.communicate(timeout=SETTLES)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        pytest.fail("the -d never answered: it waits for a server that will not come")
    assert out.strip(), err
    return process.returncode, record_of(Result(process.returncode, out, err))


def lost_the_session(world: World) -> bool:
    """Whether a `-d`'s child has failed `Leased` and exited: its pending log says so, and no
    running process has that log in its arguments."""
    for log in (world.tau / "serve").glob(".starting-*.log"):
        with contextlib.suppress(OSError):
            if '"Leased"' in log.read_text(encoding="utf-8"):
                return not with_argument(str(log))
    return False


def slow_start(world: World, gate: Path, begun: Path) -> None:
    """A drop-in whose `start` touches `begun` and then waits for `gate`: a server held in its
    start, after it took the session's lease and before its record."""
    directory = world.tau / "extensions"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "slow.py").write_text(
        "import asyncio\n"
        "from pathlib import Path\n\n"
        "class Slow:\n"
        "    name = 'slow'\n\n"
        "    async def start(self, tree):\n"
        f"        Path({str(begun)!r}).touch()\n"
        f"        while not Path({str(gate)!r}).exists():\n"
        "            await asyncio.sleep(0.02)\n\n"
        "extensions = [Slow()]\n",
        encoding="utf-8",
    )
    world.user_config({**MOCK, "extensions": {"slow": {"start_timeout": 600}}})


def test_two_d_against_a_session_a_non_server_holds_both_fail_leased(home: World) -> None:
    """Neither waits on the other: a `-d` waits only for a holder that marked itself a server."""
    held = Session.load(existing(home))  # a lease, and no server
    try:
        both = [detach(home) for _ in range(2)]
        results = [settled(p) for p in both]
    finally:
        held.close()
    for code, said in results:
        assert code == 1, said
        error = said["error"]
        assert isinstance(error, dict)
        assert error["type"] == "Leased"
        assert f"tau --fork {OLD}" in error["message"]
    assert not (home.tau / "serve" / f"{OLD}.json").exists()


def test_d_racing_a_server_that_is_starting_prints_that_server(home: World) -> None:
    """The holder is a foreground server still in its start: the `-d` whose child lost the
    session waits for that server's record, and prints it."""
    gate, begun = home.home / "gate", home.home / "begun"
    slow_start(home, gate, begun)
    existing(home)
    server = start_foreground(home, "--json", "--session", OLD)
    racer: subprocess.Popen[str] | None = None
    try:
        wait_until(begun.exists, "the server's start")
        assert (home.tau / "serve" / f"{OLD}.starting").exists(), "it marked itself starting"
        racer = detach(home)
        wait_until(lambda: lost_the_session(home), "the -d's child failing Leased and exiting")
        gate.touch()
        code, record = settled(racer)
        assert code == 0, record
        assert record["started"] is False
        assert record["pid"] == server.pid
        assert json.loads(first_line(server))["pid"] == server.pid
        assert not (home.tau / "serve" / f"{OLD}.starting").exists(), "the record replaced it"
    finally:
        if racer is not None:
            racer.kill()
            racer.communicate()
        signal_to(server, CLEAN_STOPS[0])
        server.communicate(timeout=SETTLES)


# -d and a server slow to answer: no bound of time but the server's life (D21 section 9)


def stalled_at_hello(world: World, *argv: str) -> tuple[subprocess.Popen[str], int]:
    """A `-d` whose server has written its record and does not answer `hello`, and that
    server's pid: the `-d` is stopped while its server starts (held by `slow_start`), the server
    is let go, and stopped once its record is written; then the `-d` goes on. As a loaded machine
    makes a server slower to answer than any guess, without a guess."""
    gate, begun = world.home / "gate", world.home / "begun"
    slow_start(world, gate, begun)
    existing(world)
    racer = start_foreground(world, "-d", "--json", "--session", OLD, *argv)
    wait_until(begun.exists, "the server's start")
    racer.send_signal(signal.SIGSTOP)  # before the record: it cannot have asked yet
    gate.touch()
    record = world.tau / "serve" / f"{OLD}.json"
    wait_until(record.exists, "the server's record")
    server = int(json.loads(record.read_text(encoding="utf-8"))["pid"])
    os.kill(server, signal.SIGSTOP)
    racer.send_signal(signal.SIGCONT)
    return racer, server


def notice_of(racer: subprocess.Popen[str]) -> str:
    """The `-d`'s notice that its server has not answered, or what it said before it ended
    without one. Its other lines on stderr (a missing web client) are passed over."""
    assert racer.stderr is not None
    bound = threading.Timer(SETTLES, racer.kill)  # a failure bound: the notice never came
    bound.start()
    try:
        said = ""
        while line := racer.stderr.readline():
            if "waiting for the server" in line:
                return line
            said += line
    finally:
        bound.cancel()
    out, _ = racer.communicate()
    pytest.fail(f"the -d ended ({racer.returncode}) without a notice: {out}{said}")


@posix_only
@pytest.mark.parametrize("argv", [[], ["--no-unix"]], ids=["socket", "http"])
def test_d_waits_for_its_server_to_answer_however_slow_it_is(home: World, argv: list[str]) -> None:
    """A server that wrote its record and is slow to answer `hello` (a loaded machine) is waited
    for, not failed after a guessed time: the `-d` says once what it waits for, and prints the
    record when the server answers."""
    racer, server = stalled_at_hello(home, *argv)
    try:
        notice = notice_of(racer)
        assert f"waiting for the server of {OLD} (pid {server}) to answer" in notice, notice
        assert f"kill -9 {server}" in notice
        os.kill(server, signal.SIGCONT)
        code, record = settled(racer)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(server, signal.SIGCONT)
    assert code == 0, record
    assert record["started"] is True
    assert record["pid"] == server
    assert serve(home, "--stop", "--session", OLD).code == 0


@posix_only
def test_d_waiting_for_its_server_to_answer_fails_when_that_server_dies(home: World) -> None:
    """The wait for `hello` is bounded by the server's life: a server that dies before it
    answers ends the `-d` with exit 1, naming how it exited."""
    racer, server = stalled_at_hello(home)
    notice_of(racer)
    kill(server)
    code, said = settled(racer)
    assert code == 1, said
    error = said["error"]
    assert isinstance(error, dict)
    assert "the server exited with status -9 before it answered" in error["message"]


def test_a_starting_mark_whose_holder_is_gone_is_ignored_and_removed(home: World) -> None:
    """A mark names a live pid that holds nothing (a server died, its pid was reused): while the
    lease is held the `-d` cannot tell, and once the lease is free it fails `Leased` at once and
    removes the mark."""
    serve_dir = home.tau / "serve"
    serve_dir.mkdir(mode=0o700)
    mark = serve_dir / f"{OLD}.starting"
    mark.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    held = Session.load(existing(home))
    racer = detach(home)
    try:
        wait_until(lambda: lost_the_session(home), "the -d's child failing Leased and exiting")
    finally:
        held.close()
    code, said = settled(racer)
    assert code == 1, said
    error = said["error"]
    assert isinstance(error, dict)
    assert error["type"] == "Leased"
    assert not mark.exists(), "a stale mark is removed where it is found"


STUBBORN = """
import argparse
import asyncio
import os
import signal
import sys
from pathlib import Path

from tau import start_session
from tau.cli import extension_flags, session_flags


async def main() -> None:
    parser = argparse.ArgumentParser(parents=[extension_flags(), session_flags()])
    args = parser.parse_args(["--session", sys.argv[1]])
    started = await start_session(args, environ=os.environ, cwd=Path.cwd())
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # caught, and nothing done about it
    await started.serve()
    print("serving", flush=True)
    await asyncio.Event().wait()


asyncio.run(main())
"""


@posix_only
def test_stop_says_what_it_waits_for_when_the_server_does_not_exit(home: World) -> None:
    """A program that serves the session and ignores SIGTERM: `--stop` keeps waiting (failing
    would be a guess) and says once, on stderr, what for and how to force it."""
    existing(home)
    program, env = interpreter({**home.environ, "PYTHONUNBUFFERED": "1"})
    server = subprocess.Popen(
        [program, "-c", STUBBORN, OLD],
        cwd=work(home),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stop: subprocess.Popen[str] | None = None
    bound: threading.Timer | None = None
    try:
        assert first_line(server) == "serving\n"
        stop = start_foreground(home, "--stop", "--json", "--session", OLD)
        bound = threading.Timer(SETTLES, stop.kill)  # a failure bound: the notice never came
        bound.start()
        assert stop.stderr is not None
        notice = stop.stderr.readline()
        assert f"waiting for the server of {OLD} (pid {server.pid}) to exit" in notice, notice
        assert f"kill -9 {server.pid}" in notice
        assert alive(server.pid), "it is still running: the notice does not stop the wait"
    finally:
        if bound is not None:
            bound.cancel()
        server.kill()
        server.communicate()
    assert stop is not None
    out, err = stop.communicate(timeout=SETTLES)
    assert stop.returncode == 0, err
    assert json.loads(out) == {"session": OLD, "pid": server.pid, "stopped": True}


def test_a_start_that_fails_prints_its_message_intact_and_exits_1(home: World) -> None:
    (work(home) / "AGENTS.md").write_bytes(b"\xff\xfe not utf-8")
    result = serve(home, "-d", "--json")
    assert result.code == 1
    error = record_of(result)["error"]
    assert isinstance(error, dict)
    assert error["type"] == "ContextFileError"
    assert "--no-context-files" in error["message"]
    plain = serve(home, "-d")
    assert plain.code == 1
    assert plain.out == ""
    assert plain.err.startswith("tau: ")
    assert "--no-context-files" in plain.err
    assert not list((home.tau / "serve").glob(".starting-*")), "the pending log is cleaned"


def test_a_drop_in_whose_start_raises_stops_the_server_starting_with_its_source(
    home: World,
) -> None:
    """D32 section 4: a `start` that fails is a load failure, as an import that fails is."""
    directory = home.tau / "extensions"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "nostart.py").write_text(
        "class NoStart:\n"
        "    name = 'nostart'\n\n"
        "    async def start(self, tree):\n"
        "        raise RuntimeError('no server')\n\n"
        "extensions = [NoStart()]\n",
        encoding="utf-8",
    )
    result = serve(home, "-d")
    assert result.code == 1
    assert 'extension "nostart" failed to start; tau did not start.' in result.err
    assert "extension 'nostart' did not start: RuntimeError: no server" in result.err
    assert "tau ext disable nostart" in result.err
    assert not list((home.tau / "serve").glob("*.json")), "no server record"


@pytest.mark.skipif(
    WINDOWS, reason="Windows: projects (D13) are not ported; finding one is an error"
)
def test_an_untrusted_project_is_refused_by_the_parent_before_any_child_starts(
    home: World,
) -> None:
    project = work(home)
    (project / ".tau").mkdir()
    (project / ".tau" / "config.json").write_text("{}", encoding="utf-8")
    result = serve(home, "-d", "--json")
    assert result.code == 1
    error = record_of(result)["error"]
    assert isinstance(error, dict)
    assert error["type"] == "UntrustedProject"
    assert not list((home.tau / "serve").glob("*")), "nothing was started"


def test_a_session_that_is_kept_in_memory_has_no_id_to_serve_under(home: World) -> None:
    for argv in (["-d", "--no-session"], ["--no-session"]):
        result = serve(home, *argv)
        assert result.code == 1
        assert "--no-session" in result.err


@posix_only
def test_a_socket_path_that_is_too_long_fails_naming_socket(home: World) -> None:
    long = home.home / ("deep" * 25)
    long.mkdir()
    deep = World(long, long / ".tau", {"HOME": str(long)})
    deep.user_config(MOCK)
    (long / "work").mkdir()
    result = tau(deep, "serve", "-d", cwd=long / "work")
    assert result.code == 1
    assert "--socket" in result.err
    assert not list((deep.tau / "sessions").glob("*")), "no session was left behind"


# --stop


def test_stop_ends_the_server_and_removes_its_files(home: World) -> None:
    record = record_of(serve(home, "-d", "--json", "--session", existing(home).name))
    pid = record["pid"]
    assert isinstance(pid, int)
    result = serve(home, "--stop", "--json", "--session", OLD)
    assert result.code == 0, result.err
    assert record_of(result) == {"session": OLD, "pid": pid, "stopped": True}
    wait_gone(pid)
    assert list((home.tau / "serve").iterdir()) == [], "a clean exit leaves nothing, log included"
    assert [s.id for s in list_sessions(home.tau / "sessions")] == [OLD], "the session is kept"
    again = serve(home, "--stop", "--json", "--session", OLD)
    assert record_of(again) == {"session": OLD, "pid": None, "stopped": False}
    assert serve(home, "--stop", "--session", OLD).out == f"no server is serving {OLD}\n"


class Hanging(BaseHTTPRequestHandler):
    """The parent calls `agent("sub")`; the agent's request never answers until `release` is set."""

    reached = threading.Event()
    release = threading.Event()

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body["messages"][-1]["content"] == "sub":
            Hanging.reached.set()
            Hanging.release.wait(30)
            return
        call = {
            "index": 0,
            "id": "c0",
            "type": "function",
            "function": {"name": "agent", "arguments": json.dumps({"task": "sub"})},
        }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        chunk = {
            "id": "x",
            "object": "chat.completion.chunk",
            "model": "f",
            "choices": [
                {"index": 0, "delta": {"tool_calls": [call]}, "finish_reason": "tool_calls"}
            ],
        }
        self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


def test_stop_aborts_what_is_running_and_closes_the_agents_first(home: World) -> None:
    """The server is stopped while an agent works: the agent's cursor is closed in the session,
    as an interrupted `-p` leaves it, so a later `to="agent:0:1"` resumes it instead of being told
    it is still working."""
    Hanging.reached.clear()
    Hanging.release.clear()
    model = ThreadingHTTPServer(("127.0.0.1", 0), Hanging)
    threading.Thread(
        target=model.serve_forever,
        kwargs={"poll_interval": 0.01},  # how long `shutdown` waits: the default is half a second
        daemon=True,
    ).start()
    url = f"http://127.0.0.1:{model.server_port}/v1"
    config = {"default_model": "m", "models": {"m": {"model": "m", "base_url": url}}}
    home.user_config({**config, "load": {"agents": True}})
    record = record_of(serve(home, "-d", "--json", "--session", existing(home).name))
    pid = record["pid"]
    assert isinstance(pid, int)

    async def start_work() -> None:
        async with await dial(record, "test:starter") as client:
            await client.send(0, "go")
            deadline = time.monotonic() + 20
            while not Hanging.reached.is_set():
                assert time.monotonic() < deadline, "the agent never started"
                await asyncio.sleep(0.02)

    try:
        asyncio.run(start_work())
        assert serve(home, "--stop", "--json", "--session", OLD).code == 0
        wait_gone(pid)
    finally:
        Hanging.release.set()
        model.shutdown()
        model.server_close()
    session = Session.load(home.tau / "sessions" / OLD)
    try:
        child = session.label("agent:0:1")
        assert child not in session.cursors(), "the agent's cursor is closed"
        assert dict(session.closed()).keys() == {child}
    finally:
        session.close()


def test_stop_cleans_up_a_stale_record_and_the_session_serves_again(home: World) -> None:
    record = record_of(serve(home, "-d", "--json", "--session", existing(home).name))
    pid = record["pid"]
    assert isinstance(pid, int)
    kill(pid)
    wait_gone(pid)
    result = serve(home, "--stop", "--json", "--session", OLD)
    assert record_of(result) == {"session": OLD, "pid": None, "stopped": False}
    assert not (home.tau / "serve" / f"{OLD}.json").exists()


def test_stop_names_a_session(home: World) -> None:
    result = serve(home, "--stop")
    assert result.code == 1
    assert "--session" in result.err


def test_stopping_a_server_tells_its_clients_end(home: World) -> None:
    record = record_of(serve(home, "-d", "--json", "--session", existing(home).name))

    async def watch() -> list[Event]:
        async with await dial(record, "test:watcher") as client:
            commands = await asyncio.wait_for(anext(client), 5)
            assert isinstance(commands, Commands), "the snapshot opens with the command forms"
            first = await asyncio.wait_for(anext(client), 5)
            assert isinstance(first, CursorView)
            stopper = asyncio.get_running_loop().run_in_executor(
                None, lambda: serve(home, "--stop", "--session", OLD)
            )
            rest = [e async for e in client]  # the stream ends: the driver stopped
            assert (await stopper).code == 0
            with pytest.raises(ConnectionError, match="the driver is stopped"):
                await client.node(0)
            return rest

    asyncio.run(watch())


# The server in the foreground


def test_verbose_reports_the_start_on_stderr_and_set_is_checked(home: World) -> None:
    existing(home)
    bad = serve(home, "--set", "step_limit.limit=0", "--session", OLD)
    assert bad.code == 1
    assert "at least 1" in bad.err
    server = start_foreground(
        home, "--json", "--verbose", "--set", "step_limit.limit=3", "--session", OLD
    )
    try:
        json.loads(first_line(server))
        signal_to(server, CLEAN_STOPS[0])
        assert server.wait(timeout=10) == 0
        assert server.stderr is not None
        report = server.stderr.read()
    finally:
        server.kill()
        server.communicate()
    assert f"tau: session {OLD} (opened)" in report
    assert "tau: extension step_limit" in report


def test_a_server_starts_with_session_settings_and_says_what_the_config_lacks(
    home: World,
) -> None:
    existing(home)
    home.environ["TAU_SETTINGS"] = json.dumps({"load": {"retry": False}})
    config = json.loads((home.tau / "config.json").read_text(encoding="utf-8"))
    home.user_config({**config, "load": {"deleted": True}})
    server = start_foreground(home, "--json", "--verbose", "--session", OLD)
    try:
        json.loads(first_line(server))
        signal_to(server, CLEAN_STOPS[0])
        assert server.wait(timeout=10) == 0
        assert server.stderr is not None
        report = server.stderr.read()
    finally:
        server.kill()
    assert "tau: extension step_limit" in report
    assert "tau: retry (" not in report, "TAU_SETTINGS switched it off for this server"
    assert "warning: load.deleted: no extension source has the key 'deleted'" in report


def start_foreground(world: World, *argv: str) -> subprocess.Popen[str]:
    program, env = interpreter({**world.environ, "PYTHONUNBUFFERED": "1"})
    return subprocess.Popen(
        [program, "-m", "tau", "serve", *argv],
        cwd=work(world),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        **own_console(),
    )


@pytest.mark.parametrize("stop", CLEAN_STOPS)
def test_a_foreground_server_serves_until_signalled_then_cleans_up_and_exits_0(
    home: World, stop: int
) -> None:
    existing(home)
    server = start_foreground(home, "--json", "--session", OLD)
    try:
        record = json.loads(first_line(server))
        assert record["pid"] == server.pid
        assert record["log"] is None, "a foreground server has no log"
        assert (home.tau / "serve" / f"{OLD}.json").exists()
        welcome = asyncio.run(welcome_of(record))
        assert welcome.pid == server.pid  # type: ignore[attr-defined]
        signal_to(server, stop)
        assert server.wait(timeout=10) == 0
    finally:
        server.kill()
        server.communicate()
    assert list((home.tau / "serve").iterdir()) == [], "the socket and the record are gone"


def test_a_foreground_server_names_itself_without_json(home: World) -> None:
    existing(home)
    server = start_foreground(home, "--session", OLD)
    try:
        line = first_line(server)
        where = "http://127.0.0.1:" if WINDOWS else str(home.tau / "serve" / OLD)
        assert line.startswith(f"serving {OLD} on {where}")
        signal_to(server, CLEAN_STOPS[0])
        assert server.wait(timeout=10) == 0
    finally:
        server.kill()
        server.communicate()


def test_a_second_server_for_a_held_session_fails_with_leased(home: World) -> None:
    existing(home)
    first = start_foreground(home, "--json", "--session", OLD)
    try:
        json.loads(first_line(first))  # it serves, so it holds the lease
        # A process of its own, and bounded: a second server that is not refused would serve on.
        second = start_foreground(home, "--session", OLD)
        try:
            out, err = second.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            second.kill()
            second.communicate()
            pytest.fail("the second server was not refused: it served the held session")
        assert second.returncode == 1, out
        assert "in use by another process" in err
        assert f"tau --fork {OLD}" in err
    finally:
        signal_to(first, CLEAN_STOPS[0])
        first.communicate(timeout=10)


def test_a_server_that_is_slow_to_answer_is_not_taken_for_dead(home: World) -> None:
    """A live server whose loop is busy has a socket that accepts and does not answer `hello`:
    `--stop` says so and keeps its record."""
    if sys.platform == "win32":
        pytest.skip("Windows: no Unix socket (D29: the edge alone)")
    import socket as sockets  # noqa: PLC0415 - only this test makes a socket by hand

    serve_dir = home.tau / "serve"
    serve_dir.mkdir(mode=0o700)
    where = serve_dir / f"{OLD}.sock"
    existing(home)
    listener = sockets.socket(sockets.AF_UNIX)
    listener.bind(str(where))
    listener.listen(8)
    record = {
        "socket": str(where),
        "pid": os.getpid(),
        "session": OLD,
        "cwd": str(work(home)),
        "protocol": PROTOCOL,
        "version": "x",
        "since": 0,
        "log": None,
    }
    path = serve_dir / f"{OLD}.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    try:
        result = serve(home, "--stop", "--json", "--session", OLD)
    finally:
        listener.close()
    assert result.code == 1
    error = record_of(result)["error"]
    assert isinstance(error, dict)
    assert str(where) in error["message"]
    assert path.exists(), "a timeout is not proof of death"


# Windows: the serve directory's access list (D29 section 10)


@pytest.mark.skipif(not WINDOWS, reason="Unix: the serve directory's mode (test_d_starts_...)")
def test_a_serve_directory_others_may_use_is_refused(home: World) -> None:
    """The Windows reading of mode 700: an access list that lets Everyone in is refused before
    a server starts, as a directory another user may write is on Unix."""
    serve_dir = home.tau / "serve"
    serve_dir.mkdir(parents=True)
    granted = subprocess.run(
        ["icacls", str(serve_dir), "/grant", "*S-1-1-0:(R)"],  # Everyone: read
        capture_output=True,
        text=True,
        check=False,
    )
    assert granted.returncode == 0, granted.stdout + granted.stderr
    result = serve(home, "-d", "--json", "--session", existing(home).name)
    assert result.code == 1
    error = record_of(result)["error"]
    assert isinstance(error, dict)
    assert "the serve directory" in error["message"]
    assert "S-1-1-0" in error["message"]
    assert not (serve_dir / f"{OLD}.json").exists()
