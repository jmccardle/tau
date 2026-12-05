"""`tau serve` (D21 section 9): the server in the foreground, detached with `-d`, stopped with
`--stop`, and its schema with `--schema`.

- `tau serve [session flags] [-e ...] [--socket PATH] [transport flags]` starts the session the
  shared start (`tau.start_session`) opens, binds a Unix socket and an HTTP edge (D29; `--no-unix`
  and `--no-http` turn one off; on Windows only the edge), writes the serve record, prints where
  it listens (and, to a terminal, the paste URL with the token), and serves until
  SIGTERM, SIGHUP or SIGINT (what is running is aborted and the agents it started are closed, as
  an interrupted `-p` does; then the driver stops, and with it each extension's `stop`, each
  stream gets `end`, the socket and record are removed, exit 0) or until the driver fails
  (exit 1). With `--json` it prints the record as one line.
- `tau serve -d [--json]` starts the same server detached and prints its record once a `hello`
  answers: the record of a server already serving the session with `"started": false` (a record
  whose socket does not answer is stale and replaced); a failure before the record appears, with
  its message intact, exit 1. The parent asks what needs a person (trust) first; the child has no
  terminal. The parent waits for what settles it, not for a length of time: the record answering,
  or the child exiting. The `hello` to the server it started is waited for as long as the
  connection lasts, which is the server's life; after `NOTICE_SECONDS` it says once, on stderr,
  what it waits for. A child that lost the session to another process fails `Leased`; the
  parent then waits on for the record only while the holder is a server starting (its starting
  mark, `tau._serve_record.starting`), and otherwise fails with the `Leased` error at once (the
  holder is no server, and will never write a record). A server, in the foreground or the child
  of `-d`, writes its starting mark as soon as it holds the session's lease.
- `tau serve --stop [session flags]` checks that the recorded pid answers `hello`, asks it to
  stop (`POST /shutdown` on its HTTP edge, with the token; SIGTERM to a server with no edge, or one
  whose edge does not take it), and waits for the record to go.

On Windows the server listens on the edge alone, so `--no-http` is refused; `-d`'s child is
started as `tau._detach_windows` says, and the console's Ctrl+C and Ctrl+Break stop a foreground
server as SIGINT does.

`--json` output is one JSON object per line: the record (with `started` for `-d`), an error
`{"error": {"type", "message"}}`, and `--stop`'s `{session, pid, stopped}`.
"""

import argparse
import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol, TextIO

import httpx

from tau._choice import choose_session
from tau._config import ConfigError
from tau._core import CursorClosed
from tau._detach_windows import spawn as spawn_windows
from tau._driver import Driver
from tau._http_edge import SHUTDOWN, HttpEdge
from tau._project_read import safe_block, safe_text
from tau._protocol import schema_text
from tau._serve import Server, serve_session
from tau._serve_record import (
    ServeFailed,
    ServeRecord,
    alive,
    checked_socket,
    live_record,
    live_server,
    log_path,
    probe_record,
    read_record,
    record_path,
    remove_mark,
    serve_directory,
    socket_path,
    starting,
    write_mark,
)
from tau._session_start import Started, start_report, start_session_on_lease
from tau._sessions import SessionFlags, is_leased, read_name
from tau._signals import ENDING
from tau._startup import load_config, prompts
from tau._trust import tau_home
from tau._web_client import MISSING, installed, web_client

IDLE_SECONDS: Final = 600.0
"""How long a detached server rests (no client connected, every cursor at rest) before it exits."""
WIND_DOWN_SECONDS: Final = 3.0
"""How long a stopping server waits for aborted cursors to rest. A hook never returns on an abort
(M7), so the wait is bounded; past it the driver stops as a crash would. `--stop` waits for the
server to exit, which these bounds make sure of."""
_POLL: Final = 0.05


class Process(Protocol):
    """What a command runs in: the streams, environment and directory `tau.cli.main` was given,
    and the arguments after `serve`."""

    @property
    def stdin(self) -> TextIO: ...
    @property
    def stdout(self) -> TextIO: ...
    @property
    def stderr(self) -> TextIO: ...
    @property
    def environ(self) -> Mapping[str, str]: ...
    @property
    def cwd(self) -> Path: ...
    @property
    def argv(self) -> Sequence[str]: ...


def error_line(error: BaseException) -> str:
    """`error` as the JSON line `--json` prints and a detached child leaves in its log."""
    kind = error.kind if isinstance(error, ServeFailed) else type(error).__name__
    return json.dumps({"error": {"type": kind, "message": str(error)}})


def serve(run: Process, args: argparse.Namespace) -> int:
    """`tau serve` as `args` (parsed by `tau.cli`) say."""
    if args.schema:
        run.stdout.write(schema_text())
        return 0
    if args.stop:
        return asyncio.run(_stop(run, args))
    if args.detached_log is None:  # the process a person started, not the child of `-d`
        _warn_without_client(run, args)
    if args.detach and args.detached_log is None:
        return asyncio.run(_detach(run, args))
    return asyncio.run(_foreground(run, args))


def _warn_without_client(run: Process, args: argparse.Namespace) -> None:
    """Say that τ's web client is not installed, when the edge would serve the help page: a
    broken install, which the server outlives (it still serves the wire)."""
    wants_installed = not (args.no_http or args.no_web or args.web_root is not None)
    if not wants_installed:
        return
    try:
        missing = installed() is None
    except ValueError:
        return  # a `tau_web` without a client: `transports` refuses it, naming it
    if missing:
        run.stderr.write("tau: " + MISSING + "\n")


def _emit(run: Process, data: Mapping[str, object]) -> None:
    run.stdout.write(json.dumps(data) + "\n")


# The server, in the foreground


async def _foreground(run: Process, args: argparse.Namespace) -> int:
    """Start the session, serve it, and clean up. The child of `-d` is this, with `detached_log`
    (the file its output goes to until the session's id names the log) and the idle exit."""
    home = tau_home(run.environ)
    directory = serve_directory(home)
    flags = SessionFlags.of(args, run.cwd)
    if flags.no_session:
        raise ConfigError(
            "a served session is kept: --no-session has no id to name its socket and record"
        )
    unix, http = transports(args, run.cwd)
    explicit = None if args.socket is None else Path(os.path.abspath(run.cwd / args.socket))
    if explicit is not None:
        checked_socket(explicit)
    marked: list[str] = []

    def mark(lease: Path) -> None:
        write_mark(directory, lease.name)
        marked.append(lease.name)

    try:
        started = await start_session_on_lease(
            args,
            environ=run.environ,
            cwd=run.cwd,
            prompts=prompts(run.stdin, run.stdout),
            on_lease=mark,
        )
    except BaseException:
        for session in marked:
            remove_mark(directory, session)
        raise
    for warning in started.warnings:
        run.stderr.write("tau: " + safe_block(warning) + "\n")
    if args.verbose:
        for line in start_report(started):
            run.stderr.write("tau: " + safe_block(line) + "\n")
    session = None if started.directory is None else started.directory.name
    assert session is not None  # `--no-session` was refused above
    try:
        socket = (explicit or socket_path(directory, session)) if unix else None
    except BaseException:
        remove_mark(directory, session)  # this process's alone: a new holder's is kept
        await started.stop()
        raise
    return await _serving(run, args, started, _Place(home, directory, session, socket, http))


def transport_flags(parser: argparse.ArgumentParser) -> None:
    """`tau serve`'s flags for where it listens (D29)."""
    unix = parser.add_mutually_exclusive_group()
    unix.add_argument(
        "--unix",
        action="store_true",
        help="listen on the Unix socket (the default; not on Windows)",
    )
    unix.add_argument("--no-unix", action="store_true", help="do not listen on the Unix socket")
    parser.add_argument("--no-http", action="store_true", help="do not listen over HTTP")
    parser.add_argument(
        "--port",
        type=int,
        metavar="N",
        help="listen over HTTP on port N, or fail if it is taken (default, or 0: 3393 if it is "
        "free, else any free port)",
    )
    parser.add_argument(
        "--host",
        metavar="ADDR",
        help="the address to listen on over HTTP (default 127.0.0.1)",
    )
    parser.add_argument(
        "--allow-network",
        action="store_true",
        help="allow a --host that is not loopback: anyone who can reach it and has the token",
    )
    parser.add_argument(
        "--allow-origin",
        action="append",
        default=[],
        metavar="ORIGIN",
        help="let web pages from ORIGIN call over HTTP (repeatable; default: none)",
    )
    parser.add_argument(
        "--web-root",
        metavar="DIR",
        help="serve the built web client in DIR over HTTP (default: the installed tau_web's)",
    )
    parser.add_argument(
        "--no-web",
        action="store_true",
        help="serve no web client over HTTP, only the wire",
    )
    parser.add_argument(
        "--quiet", action="store_true", help="do not print the URL with the token in it"
    )


def transports(args: argparse.Namespace, cwd: Path) -> tuple[bool, HttpEdge | None]:
    """Whether to listen on the Unix socket, and the HTTP edge to listen on (`None`: none), as
    the flags say (`--web-root` is read from `cwd`). `ConfigError` for flags that leave nowhere to
    listen or contradict each other: both off, `--socket` without the socket, `--port`, `--host`,
    `--allow-origin`, `--web-root` or `--no-web` without HTTP, `--web-root` with `--no-web`,
    `--unix` or `--no-http` on Windows, a port out of range, a host that is not loopback without
    `--allow-network`, a web root (or an installed `tau_web`) that holds no client."""
    if sys.platform == "win32" and args.unix:
        raise ConfigError("--unix is not available on Windows: tau serve listens over HTTP there")
    if sys.platform == "win32" and args.no_http:
        raise ConfigError(
            "--no-http is not available on Windows: tau serve listens over HTTP alone there"
        )
    unix = sys.platform != "win32" and not args.no_unix
    if not unix and args.socket is not None:
        raise ConfigError("--socket names the Unix socket, which --no-unix turns off")
    if args.no_http:
        _without_http(args, unix=unix)
        return unix, None
    if args.port is not None and args.port < 0:
        raise ConfigError(f"port {args.port} is not a TCP port (0 to 65535)")
    web_root = None if args.web_root is None else Path(os.path.abspath(cwd / args.web_root))
    try:
        edge = HttpEdge(
            host=args.host or "127.0.0.1",
            port=args.port or None,  # 0 is "any": 3393 first, as no --port is
            origins=tuple(args.allow_origin),
            allow_network=args.allow_network,
            web_root=web_root,
            web=not args.no_web,
        )
        web_client(web_root, web=edge.web)  # a client that cannot load is said now
    except ValueError as e:
        raise ConfigError(str(e)) from None
    return unix, edge


def _without_http(args: argparse.Namespace, *, unix: bool) -> None:
    """`ConfigError` for `--no-http` with no socket either, or with flags that configure HTTP."""
    if not unix:
        raise ConfigError("--no-unix and --no-http leave the server nowhere to listen")
    named = (("--port", args.port), ("--host", args.host), ("--web-root", args.web_root))
    given = [f for f, v in named if v is not None]
    given += ["--allow-origin"] if args.allow_origin else []
    given += ["--no-web"] if args.no_web else []
    if given:
        raise ConfigError(f"{' and '.join(given)} configure HTTP, which --no-http turns off")


@dataclass(frozen=True)
class _Place:
    """Where a served session's files are: the τ `home`, its serve `directory`, the `session`
    id, the `socket` (`None`: no socket) and the HTTP `edge` (`None`: none)."""

    home: Path
    directory: Path
    session: str
    socket: Path | None
    edge: HttpEdge | None


async def _serving(run: Process, args: argparse.Namespace, started: Started, place: _Place) -> int:
    detached = args.detached_log is not None
    session, socket = place.session, place.socket
    loop = asyncio.get_running_loop()
    signalled = asyncio.Event()  # before the record says we are up: SIGTERM then means a clean stop
    _on_signals(loop, signalled.set)
    log = log_path(place.directory, session) if detached else None
    try:
        server = await serve_session(
            started.driver,
            socket,
            session=session,
            cwd=started.cwd,
            home=place.home,
            release=started.stop,
            idle=IDLE_SECONDS if detached else None,
            log=None if log is None else (Path(args.detached_log), log),
            http=place.edge,
            name=None if started.directory is None else read_name(started.directory),
            stop=signalled.set,
        )
    except BaseException:
        remove_mark(place.directory, session)
        await started.stop()  # once: from here the server's `close` releases the session
        raise
    remove_mark(place.directory, session)  # the record says it all now
    failure: Exception | None = None
    try:
        record = server.record
        assert record is not None  # `serve_session` wrote it
        if args.json:
            _emit(run, json.loads(record.text()))
        else:
            _banner(run, args, record, "serving")
        run.stdout.flush()
        failure = await _until_done(server, signalled)
        server.stop_accepting()
        if failure is None:
            await _wind_down(started.driver)
    finally:
        try:
            _off_signals(loop)
        finally:
            await server.close()  # the driver, the socket, the lease, then the record
    if failure is None and log is not None:
        log.unlink(missing_ok=True)  # kept when the driver failed: it says why
    if failure is not None:
        raise ServeFailed(f"the driver failed: {type(failure).__name__}: {failure}")
    return 0


_STOPPING: Final = (
    (signal.SIGINT, signal.SIGBREAK) if sys.platform == "win32" else (*ENDING, signal.SIGINT)
)
"""The signals that stop a server cleanly: SIGTERM, SIGHUP (the terminal of a foreground server
closed) and SIGINT. Windows has no SIGTERM to catch and no SIGHUP: there they are the console's
Ctrl+C and Ctrl+Break, and `--stop` goes over HTTP."""


def _on_signals(loop: asyncio.AbstractEventLoop, then: Callable[[], None]) -> None:
    """Run `then` in `loop` on any of `_STOPPING`. Windows' event loop has no
    `add_signal_handler`: there the handler is the interpreter's, which runs in the main thread
    and hands `then` to the loop."""

    def handler(_number: int, _stack: object) -> None:
        loop.call_soon_threadsafe(then)

    for number in _STOPPING:
        if sys.platform == "win32":
            signal.signal(number, handler)
        else:
            loop.add_signal_handler(number, then)


def _off_signals(loop: asyncio.AbstractEventLoop) -> None:
    for number in _STOPPING:
        if sys.platform == "win32":
            signal.signal(number, signal.default_int_handler)
        else:
            loop.remove_signal_handler(number)


async def _wind_down(driver: Driver) -> None:
    """Abort every cursor and wait for each to rest, so a tool that started an agent is
    cancelled and closes the agent's cursor (D24 section 8): the session is left as an
    interrupted `-p` leaves it, not as a crash. Bounded by `WIND_DOWN_SECONDS`."""
    async with driver.client("serve:stop") as client:
        cursors = list(driver.session.cursors())
        for cursor in cursors:
            with contextlib.suppress(CursorClosed):  # an agent closed since the list was made
                await client.abort(cursor)
        with contextlib.suppress(TimeoutError, CursorClosed):
            async with asyncio.timeout(WIND_DOWN_SECONDS):
                for cursor in cursors:
                    await driver.rest(cursor)


async def _until_done(server: Server, signalled: asyncio.Event) -> Exception | None:
    """Wait for `signalled` (`None`), or for the server to return: the driver failed (its
    failure) or the detached server rested long enough (`None`)."""
    waiting = asyncio.ensure_future(server.wait())
    stopping = asyncio.ensure_future(signalled.wait())
    try:
        await asyncio.wait({waiting, stopping}, return_when=asyncio.FIRST_COMPLETED)
        return waiting.result() if waiting.done() else None
    finally:
        waiting.cancel()
        stopping.cancel()


# -d


async def _detach(run: Process, args: argparse.Namespace) -> int:
    """Print the record of the server of the session, starting one detached unless one answers."""
    home = tau_home(run.environ)
    directory = serve_directory(home)
    flags = SessionFlags.of(args, run.cwd)
    if flags.no_session:
        raise ConfigError(
            "a served session is kept: --no-session has no id to name its socket and record"
        )
    choice = choose_session(flags, home=home, cwd=run.cwd)
    existing = choice.source.id if choice.kind == "existing" and choice.source else None
    if existing is not None:
        record = await live_record(directory, existing, choice.source and choice.source.path)
        if record is not None:
            return _announce(run, args, record, started=False)
    # What needs a person is asked here; the child has no terminal.
    load_config(choice.cwd, run.environ, ask=prompts(run.stdin, run.stdout).ask)
    # One name per call, not per process: two `-d` in one process must not share a log.
    handle, name = tempfile.mkstemp(prefix=".starting-", suffix=".log", dir=directory)
    os.close(handle)
    pending = Path(name)
    child, broke_away = _spawn(run, pending)
    lease = choice.source.path if existing is not None and choice.source else None
    found = await _record_of(directory, existing, lease, child, pending, stderr=run.stderr)
    if found is not None:
        pending.unlink(missing_ok=True)
        started = found.pid == child.pid
        if started and not broke_away:
            run.stderr.write(_IN_JOB + "\n")
        return _announce(run, args, found, started=started, broke_away=broke_away or not started)
    raise _why_not(child, pending, existing)


_IN_JOB: Final = (
    "tau: the server could not leave this process's job (the job forbids breakaway), so it "
    "stops when the program that started this one closes the job"
)


def _spawn(run: Process, pending: Path) -> tuple[subprocess.Popen[bytes], bool]:
    """The detached server: this command line without `-d` and `--json`, with the log it writes
    until it knows its session's id, run by this interpreter with this interpreter's flags (`-I`
    among them: a runtime started isolated keeps the user's site-packages out of its server too).
    No terminal, its own session (on Windows: `tau._detach_windows`). With it, whether it left
    this process's job (always, but on Windows)."""
    kept = [a for a in run.argv if a not in ("-d", "--detach", "--json")]
    command = [
        sys.executable,
        *interpreter_flags(),
        *("-m", "tau", "serve", *kept, "--detached-log", str(pending)),
    ]
    if sys.platform == "win32":
        spawned = spawn_windows(command, pending, run.cwd, run.environ)
        return spawned.process, spawned.broke_away
    with os.fdopen(os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as log:
        child = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            cwd=run.cwd,
            env=dict(run.environ),
            start_new_session=True,
        )
    return child, True


def interpreter_flags() -> list[str]:
    """The flags this interpreter was started with that decide what a child imports and how
    (`-I`, or `-E`, `-s` and `-P`; `-B`; `-O`), for a child that must import as this process did."""
    flags = sys.flags
    if flags.isolated:
        chosen = ["-I"]  # -E, -s and -P together
    else:
        chosen = [
            f
            for f, on in (
                ("-E", flags.ignore_environment),
                ("-s", flags.no_user_site),
                ("-P", flags.safe_path),
            )
            if on
        ]
    if flags.dont_write_bytecode:
        chosen.append("-B")
    if flags.optimize:
        chosen.append("-" + "O" * flags.optimize)
    return chosen


async def _record_of(  # noqa: PLR0913 - the session, the child and its log, and who is told
    directory: Path,
    session: str | None,
    lease: Path | None,
    child: subprocess.Popen[bytes],
    pending: Path,
    *,
    stderr: TextIO,
) -> ServeRecord | None:
    """The record of a server that answers: the session's (its own, or the holder's if `child`
    lost the session), else the one `child` writes. `None` once `child` has failed for a reason
    that no record will cure: an error of its own, or `Leased` when the holder of the session
    (`lease`, its directory) is no server starting. No bound of time: each step of a server's
    start is bounded by its own (an extension's `start_timeout`), so `child` writes its record or
    exits, and a holder that is starting writes its record, exits or dies (and lets go of the
    lease); its `hello` is answered or its connection breaks (`_answers`)."""
    told: list[ServeRecord] = []

    def notice(record: ServeRecord) -> None:
        if not told:  # once: a probe over HTTP gives up with its line's bound and is asked again
            told.append(record)
            stderr.write(_not_answering(record) + "\n")
            stderr.flush()

    while True:
        record = await _candidate(directory, session, child.pid)
        if record is not None and await _answers(record, notice):
            return record
        if child.poll() is not None:
            if not _leased(child, pending):
                return None
            if session is None or lease is None or not starting(directory, session, lease):
                # The holder wrote its record before it removed its mark: a last look.
                record = await _candidate(directory, session, child.pid)
                live = record is not None and await _answers(record, notice)
                return record if live else None
        await asyncio.sleep(_POLL)


async def _answers(record: ServeRecord, notice: Callable[[ServeRecord], None]) -> bool:
    """Whether the server `record` names answers `hello`, waited for with no bound of time: the
    connection is to the server's own socket or port (it bound them before it wrote the record),
    so it is answered, or it breaks when the server dies. A server slower than `NOTICE_SECONDS`
    (a loaded machine; a stopped or wedged process) is given to `notice`. A probe that fails (the
    server died, or is exiting, mid-`hello`; the HTTP line's own `CONNECT_SECONDS`) is no answer:
    `_record_of` looks again, and sees the server gone, its endpoint refusing, or it answering."""
    asking = asyncio.ensure_future(probe_record(record, bound=None))
    try:
        done, _ = await asyncio.wait({asking}, timeout=NOTICE_SECONDS)
        if not done:
            notice(record)
        return await asking is not None
    except ServeFailed:
        return False
    finally:
        asking.cancel()


def _not_answering(record: ServeRecord) -> str:
    return safe_text(
        f"tau: waiting for the server of {record.session} (pid {record.pid}) to answer at "
        f"{record.endpoints()}; it is running and has not answered yet. To stop it: "
        f"{_force(record.pid)}"
    )


def _leased(child: subprocess.Popen[bytes], pending: Path) -> bool:
    """Whether `child` failed because another process holds the session: the winner of that race
    writes the record this parent then prints."""
    said = _last_error(pending)
    return said is not None and said[0] == "Leased"


async def _candidate(directory: Path, session: str | None, pid: int) -> ServeRecord | None:
    """The record to try: the named session's, or whichever record has `pid`."""
    if session is not None:
        return read_record(record_path(directory, session))
    for path in directory.glob("*.json"):
        record = read_record(path)
        if record is not None and record.pid == pid:
            return record
    return None


def _why_not(child: subprocess.Popen[bytes], pending: Path, session: str | None) -> ServeFailed:
    """The failure of a `-d` that got no record (its child has exited): what the child said, or
    its exit status."""
    code = child.wait()
    said = _last_error(pending)
    if said is not None:
        pending.unlink(missing_ok=True)
        return ServeFailed(said[1], said[0])
    return ServeFailed(
        f"the server exited with status {code} before it answered; its output is in {pending}"
        + ("" if session is None else f" (session {session})")
    )


def _last_error(log: Path) -> tuple[str, str] | None:
    """The `{"error": ...}` line a failed child left last in its log: its type and message."""
    with contextlib.suppress(OSError):
        for line in reversed(log.read_text(encoding="utf-8").splitlines()):
            with contextlib.suppress(ValueError, KeyError, TypeError):
                error = json.loads(line)["error"]
                return str(error["type"]), str(error["message"])
    return None


def _announce(
    run: Process,
    args: argparse.Namespace,
    record: ServeRecord,
    *,
    started: bool,
    broke_away: bool = True,
) -> int:
    """Print `record` (`-d`): `started` says whether this call started it, and `breakaway`
    false (Windows only) that the server it started is still in this process's job."""
    if args.json:
        extra = {} if broke_away else {"breakaway": False}
        _emit(run, {**json.loads(record.text()), "started": started, **extra})
    else:
        _banner(run, args, record, "started" if started else "already serving")
    return 0


def _serves_client(run: Process, args: argparse.Namespace) -> bool:
    """Whether the edge serves a web client (else its `/` is the help page)."""
    root = None if args.web_root is None else run.cwd / args.web_root
    try:
        return web_client(root, web=not args.no_web).root is not None
    except ValueError:
        return False


def paste_url(record: ServeRecord) -> str | None:
    """The URL a person pastes into a web client: the edge's, with the token in the fragment
    (which a browser does not send to the server). `None` for a server without an edge."""
    if record.url is None or record.token is None:
        return None
    return f"{record.url}#token={record.token}"


def _banner(run: Process, args: argparse.Namespace, record: ServeRecord, verb: str) -> None:
    """`VERB SESSION on ENDPOINTS (pid N)`, then the paste URL, unless `--quiet` or stdout is no
    terminal (a log, a pipe): it holds the token."""
    run.stdout.write(
        safe_text(f"{verb} {record.session} on {record.endpoints()} (pid {record.pid})") + "\n"
    )
    pasted = paste_url(record)
    if pasted is not None and not args.quiet and run.stdout.isatty():
        label = "open" if _serves_client(run, args) else "for a web client"
        run.stdout.write(safe_text(f"{label}: {pasted}") + "\n")


# --stop


async def _stop(run: Process, args: argparse.Namespace) -> int:
    """Ask the server of the session to stop if it answers (`_ask_to_stop`), and wait for its
    record to go."""
    home = tau_home(run.environ)
    directory = serve_directory(home)
    choice = choose_session(SessionFlags.of(args, run.cwd), home=home, cwd=run.cwd)
    if choice.kind != "existing" or choice.source is None:
        raise ConfigError("--stop names the session to stop: -c, -r or --session REF")
    session = choice.source.id
    found = await live_server(directory, session, choice.source.path)
    if found is None:
        result: Mapping[str, object] = {"session": session, "pid": None, "stopped": False}
    else:
        record, welcome = found
        if welcome.pid != record.pid:
            raise ServeFailed(
                f"{record_path(directory, session)} names pid {record.pid}, "
                f"but the server at {record.endpoints()} is pid {welcome.pid}"
            )
        await _ask_to_stop(record)
        await _gone(record_path(directory, session), record, choice.source.path, run.stderr)
        result = {"session": session, "pid": record.pid, "stopped": True}
    if args.json:
        _emit(run, result)
    elif result["stopped"]:
        run.stdout.write(safe_text(f"stopped {session} (pid {result['pid']})") + "\n")
    else:
        run.stdout.write(safe_text(f"no server is serving {session}") + "\n")
    return 0


STOP_SECONDS: Final = 5.0
"""How long `--stop` waits for the edge to answer `POST /shutdown`."""


async def _ask_to_stop(record: ServeRecord) -> None:
    """`POST /shutdown` to the server's edge, with its token; SIGTERM to a server with no edge
    (Unix only), or to one whose edge answers 404 (a program that embeds τ, or a τ before
    `/shutdown`), as `--stop` always did. `ServeFailed` if the edge refuses or does not answer,
    and on Windows for a 404: there is no signal to fall back on."""
    if record.url is None or record.token is None:
        os.kill(record.pid, signal.SIGTERM)  # a socket-only server: never on Windows
        return
    url = record.url.rstrip("/") + SHUTDOWN
    try:
        async with httpx.AsyncClient(timeout=STOP_SECONDS, trust_env=False) as http:
            response = await http.post(url, headers={"Authorization": f"Bearer {record.token}"})
    except httpx.HTTPError as e:
        raise ServeFailed(
            f"the server (pid {record.pid}) did not take the stop at {url}: {e}"
        ) from e
    if response.status_code == 202:  # noqa: PLR2004 - Accepted
        return
    if response.status_code == 404 and sys.platform != "win32":  # noqa: PLR2004 - Not Found
        os.kill(record.pid, signal.SIGTERM)
        return
    raise ServeFailed(
        f"the server (pid {record.pid}) refused the stop at {url}: "
        f"{response.status_code} {response.text.strip()}"
    )


NOTICE_SECONDS: Final = 3.0
"""How long `--stop` waits for a server to exit, and `-d` for the server it started to answer
`hello`, before it says, once, what it waits for. A notice, never a bound: the wait goes on."""


async def _gone(path: Path, record: ServeRecord, session: Path, stderr: TextIO) -> None:
    """Wait for the server to be gone: its record is (it goes last, after the lease is released),
    or its process has exited, or its socket refuses and nothing holds the session; the last two
    are what a program that embeds τ and dies of the signal leaves: a stale record, removed here.
    No bound of time: a stopping server's own steps are bounded (`WIND_DOWN_SECONDS`, `GRACE`,
    each extension's `stop_timeout`), so it exits; one that does not (a program that catches the
    signal and goes on) is waited for, and after `NOTICE_SECONDS` `stderr` is told, once, what
    `--stop` waits for and how to force it."""
    loop = asyncio.get_running_loop()
    notice: float | None = loop.time() + NOTICE_SECONDS
    while path.exists():
        if notice is not None and loop.time() >= notice:
            stderr.write(_still_running(record) + "\n")
            stderr.flush()
            notice = None
        try:
            answered = await probe_record(record)
        except ServeFailed:
            answered = record  # a server mid-exit is no proof it is gone: ask again
        if not alive(record.pid) or (answered is None and not is_leased(session)):
            with contextlib.suppress(ConfigError):  # not a record now: not ours to judge
                if read_record(path) == record:  # a new server may have written its own
                    path.unlink(missing_ok=True)
            return
        await asyncio.sleep(_POLL)


def _still_running(record: ServeRecord) -> str:
    return safe_text(
        f"tau: waiting for the server of {record.session} (pid {record.pid}) to exit; "
        f"it was asked to stop and is still running. To force it: {_force(record.pid)}"
    )


def _force(pid: int) -> str:
    """The command that ends process `pid` whatever it is doing (a stopped one too)."""
    return f"taskkill /F /PID {pid}" if sys.platform == "win32" else f"kill -9 {pid}"
