"""`tau` with no `-p` (D23 section 1): the order of the launch.

One asyncio loop: `open_client` first, with prompts on the plain terminal (a trust question is
asked before the screen opens, the start report of `--verbose` goes to standard error before it
too), then `await TauApp(...).run_async()` on the same loop as the driver, then `Opened.close`.
Everything that can refuse the launch (usage, an unknown theme, a session another process holds,
flags a server would ignore) does so before the screen is taken.

`-r` runs the session picker first, as a small app of its own (`PickerApp`), and becomes
`--session ID`. SIGTERM and SIGHUP (the terminal closed) end the app as leaving it does, then
the session closes as on any exit (`tau._signals`): the status is 128 + the signal. When the
person leaves the screen for another session (Ctrl+O, Ctrl+N) the launch
returns the `Switch` after closing the session, and `tui_mode` replaces the process with `tau`
started for it (D23 section 5).
"""

import asyncio
import errno
import io
import os
import select
import sys
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Protocol, TextIO

from tau._config_layers import read_models
from tau._events import CursorView
from tau._launch import UsageError
from tau._open import Opened, client_id, open_client
from tau._print_mode import detach
from tau._project_read import safe_block
from tau._session_start import start_report
from tau._sessions import SessionFlags, UnknownSession, list_sessions, sessions_directory
from tau._signals import HANGUP, off_ending, on_ending, status
from tau._startup import prompts
from tau._trust import tau_home, user_config_path
from tau.tui._app import TauApp
from tau.tui._switch import PickerApp, Switch, session_holders, switch_argv
from tau.tui._themes import ThemeError, build_theme_registry, resolve_theme


class Process(Protocol):
    """What `tau.cli.main` was given."""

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


def chosen_theme(home: Path, given: str | None) -> str | None:
    """The theme to run in: `--theme`, else the user's config file's `tui.theme`, else `None` (the
    default). `ThemeError` (a `ConfigError`) for a name that is no theme; `ConfigError` for a
    config file the loader refuses."""
    name = given if given is not None else read_models(user_config_path(home)).tui.get("theme")
    failed: list[str] = []
    registry = build_theme_registry(home, errors=failed)
    try:
        resolve_theme(name, registry)
    except ThemeError as e:
        if failed:  # the theme asked for may be one of the files that did not load
            raise ThemeError(f"{e}\nthemes that did not load:\n" + "\n".join(failed)) from None
        raise
    return name


def report(opened: Opened) -> list[str]:
    """The start report (`--verbose`): the start's, or for a session a server holds what its
    `Welcome` and the cursor's view say."""
    if opened.started is not None:
        return start_report(opened.started)
    assert opened.welcome is not None  # a server's client has its `Welcome`
    lines = [
        f"session {opened.welcome.session} (attached to pid {opened.welcome.pid})",
        f"working directory {opened.welcome.cwd}",
    ]
    for event in opened.snapshot:
        if isinstance(event, CursorView) and event.cursor == opened.cursor and event.model:
            lines.append(f"model {event.model}")
    return lines


class _Ended:
    """The signal that ended the launch (`tau._signals.ENDING`), and the app to end with it."""

    def __init__(self) -> None:
        self.signal: int | None = None
        self.app: TauApp | None = None
        self.task: asyncio.Task[tuple[int, Switch | None]] | None = None
        self.gone = False  # the terminal was found gone before SIGHUP came

    def __call__(self, number: int) -> None:
        """The app leaves as on a quit; before it runs, or on a second signal, the launch is
        cancelled. Either way `launch` closes the session on its way out. A SIGHUP after the
        terminal was found gone is that hangup, not a second signal."""
        if self.gone and number == HANGUP:
            return
        first = self.signal is None
        self.signal = self.signal or number
        if first and self.app is not None and self.app.is_running:
            self.app.exit(return_code=status(number))
        elif self.task is not None:
            self.task.cancel()

    def hung_up(self, terminal: TextIO) -> bool:
        """Whether the app ended by the hangup of `terminal`: τ has had SIGHUP, or the terminal
        is gone. The kernel sends SIGHUP to the session's leader, which is τ only when nothing
        started it; under a shell the shell is, and passes it on later (or never), while τ's
        reads and writes fail already. Gone, the launch ends as on SIGHUP."""
        if self.signal is not None:
            return self.signal == HANGUP
        if HANGUP is None or not _gone(terminal):
            return False
        self.signal = HANGUP
        self.gone = True
        return True

    def lost(self) -> None:
        """The terminal hung up (`_watch_hangup` saw it): the launch ends as on SIGHUP, which
        may never come, unless a signal already ends it; the SIGHUP after it is the same
        hangup."""
        if self.signal is None and HANGUP is not None:
            self(HANGUP)
        self.gone = True


if sys.platform == "darwin":

    def _queue(fd: int, flags: int = 0) -> select.kqueue:
        """A kqueue with EVFILT_READ on `fd` (plus `flags`); `OSError`, naming kqueue, for a
        descriptor it refuses (XNU attaches a knote only to a driver built on `struct tty`)."""
        queue = select.kqueue()
        try:
            change = select.kevent(fd, select.KQ_FILTER_READ, select.KQ_EV_ADD | flags)
            queue.control([change], 0)  # no room for events: an error raises
        except OSError as e:
            queue.close()
            raise OSError(e.errno, f"kqueue refuses the terminal: {e.strerror}") from None
        return queue

    def _gone(terminal: TextIO) -> bool:
        """Whether `terminal` has hung up. XNU does not revoke a terminal whose other end
        closed: it marks it a zombie (`ptcclose`, `ttymodem`), reads give end of file, writes
        EIO, and `ioctl`s still answer (`tcgetpgrp` succeeds). Its read filter reports EV_EOF
        for a zombie (`filt_tty_common`) and for a revoked one (`NOTE_REVOKE`), at once when
        it is asked."""
        queue = _queue(terminal.fileno())
        try:
            return any(e.flags & select.KQ_EV_EOF for e in queue.control(None, 1, 0))
        finally:
            queue.close()

    def _hangup_wait(terminal: TextIO, fd: int, wake: int) -> Callable[[], bool]:
        """Wait in kqueue: macOS's `poll` asks a descriptor nothing for no event (so no
        POLLHUP), and input would wake one that asks for reading. EV_CLEAR makes input wake it
        once per arrival, not as long as it is unread; EV_EOF is the hangup."""
        queue = _queue(fd, select.KQ_EV_CLEAR)
        try:
            queue.control([select.kevent(wake, select.KQ_FILTER_READ, select.KQ_EV_ADD)], 0)
        except OSError:
            queue.close()
            raise

        def wait() -> bool:
            try:
                while True:
                    for event in queue.control(None, 2):
                        if event.ident == wake:
                            return False
                        if event.flags & select.KQ_EV_EOF:
                            return True
            finally:
                queue.close()

        return wait

else:

    def _gone(terminal: TextIO) -> bool:
        """Whether `terminal` has hung up. On Linux a terminal's descriptor answers EIO to every
        request once the kernel has hung it up (`hung_up_tty_ioctl`); asking for its foreground
        process group is the least of them, and answers ENOTTY, not EIO, for what was never a
        terminal. Where a hung-up terminal answers otherwise, it is not taken as gone, and the
        error stands."""
        try:
            os.tcgetpgrp(terminal.fileno())
        except OSError as e:
            return e.errno == errno.EIO
        return False

    def _hangup_wait(terminal: TextIO, fd: int, wake: int) -> Callable[[], bool]:
        """Wait in `poll` for the terminal's POLLHUP, asked for by no event at all, so input
        does not wake it. Woken by the terminal and not gone (POLLNVAL: a system that cannot
        poll a terminal), the watch ends rather than spin; the error the app ends with is still
        looked at."""
        waiting = select.poll()
        waiting.register(fd, 0)
        waiting.register(wake, select.POLLIN)

        def wait() -> bool:
            return wake not in dict(waiting.poll()) and _gone(terminal)

        return wait


def _watch_hangup(
    terminal: TextIO, loop: asyncio.AbstractEventLoop, then: Callable[[], None]
) -> Callable[[], None] | None:
    """Run `then` in `loop` once `terminal` has hung up (`_gone`); the function that stops the
    watch. Only the session's leader hears of a hangup by signal, and under a shell that is the
    shell, which may pass SIGHUP on late or never. Meanwhile Textual reads end of file again and
    again in its input thread, and its output thread dies of EIO at its next write, after which
    the app blocks once its output queue is full: nothing in the app ends it. A thread waits
    for the hangup (`_hangup_wait`, per system) or for the stop. None, and no watch, when
    `terminal` has no descriptor (a program that embeds τ and gives it a stream of its own): no
    kernel can hang that up. `OSError` when the system will not watch the terminal."""
    try:
        fd = terminal.fileno()
    except io.UnsupportedOperation:
        return None
    wake, woken = os.pipe()
    try:
        wait = _hangup_wait(terminal, fd, wake)
    except OSError:
        os.close(wake)
        os.close(woken)
        raise

    def watch() -> None:
        if wait():
            loop.call_soon_threadsafe(then)

    thread = threading.Thread(target=watch, name="tau-hangup", daemon=True)
    thread.start()

    def stop() -> None:
        os.write(woken, b"x")
        thread.join()
        os.close(wake)
        os.close(woken)

    return stop


async def launch(
    process: Process, args: object, theme: str | None, home: Path, ended: _Ended
) -> tuple[int, Switch | None]:
    """Open the session, run the app on this loop, close the session; the exit status and where
    the person asked to go next, if they did. On a SIGTERM or SIGHUP (`ended.signal`) the
    status is 128 + the signal, or, before the app runs, `asyncio.CancelledError` is raised once
    the session is closed."""
    loop = asyncio.get_running_loop()
    ended.task = asyncio.current_task()
    on_ending(loop, ended)
    unwatch = None
    try:
        if HANGUP is not None:
            unwatch = _watch_hangup(process.stdin, loop, ended.lost)
        return await _launch(process, args, theme, home, ended)
    finally:
        if unwatch is not None:
            unwatch()
        off_ending(loop)


async def _launch(
    process: Process, args: object, theme: str | None, home: Path, ended: _Ended
) -> tuple[int, Switch | None]:
    me = client_id("tui")
    opened = await open_client(
        args,
        client=me,
        environ=process.environ,
        cwd=process.cwd,
        prompts=prompts(process.stdin, process.stdout),
        model=getattr(args, "model"),  # noqa: B009
    )
    try:
        for warning in opened.warnings:
            process.stderr.write("tau: " + safe_block(warning) + "\n")
        if getattr(args, "verbose"):  # noqa: B009
            for line in report(opened):
                process.stderr.write("tau: " + safe_block(line) + "\n")
        flags = SessionFlags.of(args, process.cwd)
        app = TauApp(
            opened.client,
            opened.cursor,
            welcome=opened.welcome,
            home=home,
            snapshot=opened.snapshot,
            cwd=process.cwd if opened.started is None else opened.started.cwd,
            theme=theme,
            reconnect=opened.reconnect if opened.started is None else None,
            sessions=sessions_directory(home, flags.directory),
        )
        ended.app = app
        try:
            await app.run_async()
        except OSError:
            # The terminal closed: the kernel sends SIGHUP, and the terminal reads and writes
            # EIO. Textual's input thread may read that first and make it the error the app
            # prints as it ends, a write that fails in turn. Both are the hangup: in
            # `ended.signal` once τ has had SIGHUP, else seen in the terminal itself; any other
            # OSError is not.
            if not ended.hung_up(process.stdin):
                raise
        if ended.signal is not None:
            return status(ended.signal), None
        return app.return_code or 0, app.switch
    finally:
        await opened.close()


def choose_session(process: Process, args: object, theme: str | None, home: Path) -> bool:
    """`-r`: show the picker (before the session starts) and make `args` name the session picked,
    as `--session ID`. False when the person cancelled. `UnknownSession` when there is none."""
    flags = SessionFlags.of(args, process.cwd)
    sessions = sessions_directory(home, flags.directory)
    rows = list_sessions(sessions)
    if not rows:
        raise UnknownSession(f"no session in {sessions} to resume")
    held = asyncio.run(session_holders(home, rows, None))
    picker = PickerApp(rows, process.cwd, held, home=home, theme=theme)
    picked = picker.run()
    if picked is None:
        return False
    setattr(args, "resume", False)  # noqa: B010
    setattr(args, "session", picked.id)  # noqa: B010
    return True


def replace_process(process: Process, args: object, theme: str | None, switch: Switch) -> None:
    """Become `tau` started for `switch`: in the directory this one was typed in, so the flags
    that name paths mean what they meant. Does not return."""
    argv = switch_argv(args, process.cwd, theme, switch)
    os.chdir(process.cwd)
    process.stdout.flush()
    os.execve(sys.executable, argv, dict(process.environ))


def tui_mode(process: Process, args: object) -> int:
    """`tau` as `args` (parsed by `tau.cli`) say: returns the exit status. `UsageError` without a
    terminal on standard input and output; `ThemeError` for an unknown theme. When the person
    leaves the screen for another session, this process is replaced by `tau` started for it."""
    if not (process.stdin.isatty() and process.stdout.isatty()):
        raise UsageError(
            "the terminal UI needs a terminal on standard input and output; "
            "`tau -p MESSAGE` sends one message without one"
        )
    home = tau_home(process.environ)
    theme = chosen_theme(home, getattr(args, "theme"))  # noqa: B009
    if getattr(args, "resume") and not choose_session(process, args, theme, home):  # noqa: B009
        process.stderr.write("tau: no session chosen\n")
        return 1
    ended = _Ended()
    try:
        code, switch = asyncio.run(launch(process, args, theme, home, ended))
    except asyncio.CancelledError:
        if ended.signal is None:
            raise
        code, switch = status(ended.signal), None
    finally:
        if ended.signal is not None and ended.signal == HANGUP:  # the last flush must not fail
            detach(process.stdout)
            detach(process.stderr)
    if switch is not None:
        replace_process(process, args, theme, switch)
    return code
