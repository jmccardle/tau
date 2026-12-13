"""An extension's lifecycle hooks (D32 section 4, proposed): `on_open`, `on_reopen`, `on_close`
and `on_abort` for what happens to a cursor, `session_new`, `session_reload` and
`session_close` for the session. When each runs, what it is handed, and what a failure in one
does."""

from pathlib import Path

import pytest
from fakes import FakeProvider, Gate, Reply
from harness import Harness, say, scenario

from tau import (
    Body,
    Cursor,
    DefinitionError,
    ExtensionLoadError,
    NodeHandle,
    NotInHook,
    Part,
    Stop,
    Subject,
    TreeHandle,
)

SYS = 1  # a new session is Config 0, System 1


class Recorder:
    """Records each lifecycle hook in `log` as `point args`, and what the cursor was then."""

    def __init__(self, name: str = "recorder", log: list[str] | None = None) -> None:
        self.name = name
        self.log: list[str] = [] if log is None else log
        self.handles: list[TreeHandle] = []

    def _record(self, tree: TreeHandle, point: str, *args: int) -> None:
        self.handles.append(tree)
        self.log.append(" ".join([point, *(str(a) for a in args)]))

    async def start(self, tree: TreeHandle) -> None:
        self.log.append("start")

    async def stop(self) -> None:
        self.log.append("stop")

    async def session_new(self, tree: TreeHandle) -> None:
        self._record(tree, "session_new")

    async def session_reload(self, tree: TreeHandle) -> None:
        self._record(tree, "session_reload")

    async def session_close(self, tree: TreeHandle) -> None:
        self._record(tree, "session_close")

    async def on_open(self, tree: TreeHandle, cursor: int) -> None:
        self._record(tree, "on_open", cursor)

    async def on_reopen(self, tree: TreeHandle, cursor: int, closed: int) -> None:
        self._record(tree, "on_reopen", cursor, closed)
        self.log.append(f"  labels {list(tree.cursor(cursor).labels)}")

    async def on_close(self, tree: TreeHandle, cursor: int) -> None:
        self._record(tree, "on_close", cursor)
        self.log.append(f"  closed {cursor in dict(tree.closed())}")

    async def on_abort(self, tree: TreeHandle, cursor: int) -> None:
        self._record(tree, "on_abort", cursor)
        if cursor in tree.cursors():
            self.log.append(f"  busy {tree.cursor(cursor).busy}")


def hooks(log: list[str]) -> list[str]:
    """`log` without `start` and `stop`."""
    return [line for line in log if line not in ("start", "stop")]


# the session's


@scenario
async def test_session_new_runs_after_every_start_and_again_for_a_loaded_session(
    tmp_path: Path,
) -> None:
    log: list[str] = []
    h = await Harness.create(tmp_path, extensions=[Recorder("a", log), Recorder("b", log)])
    assert log == ["start", "start", "session_new", "session_new"]
    log.clear()
    await h.close()
    assert log == ["session_close", "session_close", "stop", "stop"]
    log.clear()
    h = await Harness.load(tmp_path, extensions=[Recorder("a", log)])
    assert log == ["start", "session_new"], "a resumed session is new to this driver"
    await h.close()


@scenario
async def test_session_close_runs_in_reverse_load_order_before_the_stops(tmp_path: Path) -> None:
    log: list[str] = []

    class Named(Recorder):
        async def session_close(self, tree: TreeHandle) -> None:
            self.log.append(f"session_close {self.name}")

        async def stop(self) -> None:
            self.log.append(f"stop {self.name}")

    h = await Harness.create(tmp_path, extensions=[Named("a", log), Named("b", log)])
    log.clear()
    await h.close()
    assert log == ["session_close b", "session_close a", "stop b", "stop a"]


@scenario
async def test_a_session_new_that_fails_fails_the_start_and_stops_what_started(
    tmp_path: Path,
) -> None:
    log: list[str] = []

    class Broken(Recorder):
        async def session_new(self, tree: TreeHandle) -> None:
            raise RuntimeError("no state")

    with pytest.raises(ExtensionLoadError) as raised:
        await Harness.create(tmp_path, extensions=[Recorder("a", log), Broken("b", log)])
    assert str(raised.value) == "extension 'b' did not start: session_new: RuntimeError: no state"
    assert log == ["start", "start", "session_new", "stop", "stop"]


@scenario
async def test_what_session_new_tells_everyone_stands_for_clients_that_connect_later(
    tmp_path: Path,
) -> None:
    class Greeter:
        name = "greeter"

        async def session_new(self, tree: TreeHandle) -> None:
            tree.tell("welcome back")

    h = await Harness.create(tmp_path, extensions=[Greeter()])
    await h.settle()
    assert h.notices() == ["welcome back"]
    await h.close()


@scenario
async def test_session_reload_runs_on_the_new_set_once_its_starts_have_returned(
    tmp_path: Path,
) -> None:
    log: list[str] = []
    kept, gone = Recorder("kept", log), Recorder("gone", log)
    h = await Harness.create(tmp_path, extensions=[kept, gone])
    log.clear()
    await h.driver.reload([kept, Recorder("new", log)])
    assert log == ["stop", "start", "session_reload", "session_reload"]
    assert kept.log is log
    await h.close()


# the cursor's


@scenario
async def test_on_open_runs_for_a_cursor_a_client_or_an_extension_opens(tmp_path: Path) -> None:
    class Opener:
        name = "opener"

        def __init__(self) -> None:
            self.tools = (self.open_one,)

        async def open_one(self, node: NodeHandle) -> str:
            """Open a cursor."""
            return str(node.open(SYS))

    opener = Opener()
    recorder = Recorder()
    provider = FakeProvider([Reply([Part.Call("c", "open_one", "{}")], Stop.Tools), say("ok")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[recorder, opener])
    by_client = await h.client.open(SYS)
    await h.settle()
    await h.send("open one")
    await h.settle()
    by_tool = by_client + 1
    assert by_tool in h.session.cursors()
    assert hooks(recorder.log) == ["session_new", f"on_open {by_client}", f"on_open {by_tool}"]
    await h.close()


@scenario
async def test_on_close_runs_once_the_cursor_is_closed_and_a_close_is_no_abort(
    tmp_path: Path,
) -> None:
    recorder = Recorder()
    h = await Harness.create(tmp_path, extensions=[recorder])
    other = await h.client.open(SYS)
    await h.settle()
    await h.client.close_cursor(other)
    await h.settle()
    assert hooks(recorder.log) == [
        "session_new",
        f"on_open {other}",
        f"on_close {other}",
        "  closed True",
    ]
    await h.close()


@scenario
async def test_a_reopen_is_an_open_then_on_reopen_once_the_labels_have_moved(
    tmp_path: Path,
) -> None:
    recorder = Recorder()
    h = await Harness.create(tmp_path, extensions=[recorder])
    other = await h.client.open(SYS)
    await h.client.set_label(other, "scout")
    await h.client.close_cursor(other)
    await h.settle()
    recorder.log.clear()
    new = await h.client.reopen(other)
    await h.settle()
    assert recorder.log == [f"on_open {new}", f"on_reopen {new} {other}", "  labels ['scout']"]
    await h.close()


@scenario
async def test_on_abort_of_a_cursor_at_rest_runs_at_once(tmp_path: Path) -> None:
    recorder = Recorder()
    h = await Harness.create(tmp_path, extensions=[recorder])
    await h.abort()
    await h.settle()
    assert hooks(recorder.log) == ["session_new", f"on_abort {h.cursor}", "  busy False"]
    await h.close()


@scenario
async def test_on_abort_of_a_busy_cursor_runs_once_its_effect_has_ended(tmp_path: Path) -> None:
    gate = Gate()
    reply = Reply([Part.Text("hel"), Part.Text("lo")], Stop.End, gate, gate_after=1)
    recorder = Recorder()
    h = await Harness.create(
        tmp_path, provider=FakeProvider([reply]), extensions=[recorder], gates=[gate]
    )
    await h.send("hi")
    await h.settle()
    assert gate.held == 1
    assert hooks(recorder.log) == ["session_new"], "nothing while it runs"
    await h.abort()
    await h.settle()
    assert hooks(recorder.log) == ["session_new", f"on_abort {h.cursor}", "  busy False"]
    await h.close()


@scenario
async def test_a_go_to_is_no_abort(tmp_path: Path) -> None:
    recorder = Recorder()
    h = await Harness.create(tmp_path, provider=FakeProvider([say("ok")]), extensions=[recorder])
    await h.send("hi")
    await h.settle()
    await h.go_to(SYS)
    await h.settle()
    assert hooks(recorder.log) == ["session_new"]
    await h.close()


@scenario
async def test_an_abort_from_a_handle_runs_on_abort_too(tmp_path: Path) -> None:
    recorder = Recorder()

    class Aborter:
        name = "aborter"

        async def pre_step(self, cursor: Cursor, subject: Subject) -> None:
            if cursor.id == 0:  # the cursor the test sends to aborts the other
                for other in cursor.cursors():
                    if other != cursor.id:
                        cursor.abort(other)

    h = await Harness.create(
        tmp_path, provider=FakeProvider([say("ok")]), extensions=[recorder, Aborter()]
    )
    other = await h.client.open(SYS)
    await h.send("hi")
    await h.settle()
    assert hooks(recorder.log) == [
        "session_new",
        f"on_open {other}",
        f"on_abort {other}",
        "  busy False",
    ]
    await h.close()


@scenario
async def test_hooks_run_one_at_a_time_in_load_order_each_with_a_handle_retired_after(
    tmp_path: Path,
) -> None:
    log: list[str] = []
    a, b = Recorder("a", log), Recorder("b", log)
    h = await Harness.create(tmp_path, extensions=[a, b])
    log.clear()
    other = await h.client.open(SYS)
    await h.client.close_cursor(other)
    await h.settle()
    assert log == [
        f"on_open {other}",
        f"on_open {other}",
        f"on_close {other}",
        "  closed True",
        f"on_close {other}",
        "  closed True",
    ]
    handle = a.handles[-1]
    assert handle.extension == "a"
    with pytest.raises(NotInHook):
        handle.append(SYS, Body.User("late"))
    await h.close()


@scenario
async def test_a_hook_that_fails_is_told_as_an_error_and_the_next_one_runs(
    tmp_path: Path,
) -> None:
    class Failing:
        name = "failing"

        async def on_abort(self, tree: TreeHandle, cursor: int) -> None:
            raise RuntimeError("lost track")

    recorder = Recorder()
    h = await Harness.create(tmp_path, extensions=[Failing(), recorder])
    await h.abort()
    await h.settle()
    assert h.notices() == ["on_abort failed: RuntimeError: lost track"]
    assert h.notice_events()[0].extension == "failing"
    assert hooks(recorder.log) == ["session_new", f"on_abort {h.cursor}", "  busy False"]
    await h.close()


@scenario
async def test_a_lifecycle_hook_that_is_not_async_is_refused(tmp_path: Path) -> None:
    class Plain:
        name = "plain"

        def on_close(self, tree: TreeHandle, cursor: int) -> None:
            pass

    with pytest.raises(DefinitionError, match="`on_close` must be an async method"):
        await Harness.create(tmp_path, extensions=[Plain()])
