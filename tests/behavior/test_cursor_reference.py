"""A cursor's reference (D39 section 1) as a client sees it: `set_reference`, the `reference` of
each `CursorView`, what a move, `open`, `reopen` and a restart do to it, and its errors."""

from pathlib import Path

import pytest
from harness import Harness, scenario

from tau import CursorClosed, CursorView, NoSuchCursor, NoSuchNode

SYS = 1  # the system node's id: a new session is Config 0, System 1


def last_view(h: Harness, cursor: int) -> CursorView:
    views = [e for e in h.heard if isinstance(e, CursorView) and e.cursor == cursor]
    assert views, f"cursor {cursor}: no view was sent"
    return views[-1]


@scenario
async def test_a_cursor_has_no_reference_until_one_is_set(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path)
    await h.settle()
    assert last_view(h, h.cursor).reference is None
    assert (await h.view()).reference is None
    assert h.snapshot().cursors[h.cursor].reference is None
    await h.close()


@scenario
async def test_setting_and_clearing_the_reference_is_sent_in_the_next_view(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path)
    await h.settle()
    await h.client.set_reference(h.cursor, SYS)
    await h.settle()
    assert last_view(h, h.cursor).reference == SYS
    assert (await h.view()).reference == SYS
    assert h.snapshot().cursors[h.cursor].reference == SYS
    await h.client.set_reference(h.cursor, None)
    await h.settle()
    assert last_view(h, h.cursor).reference is None
    assert (await h.view()).reference is None
    await h.close()


@scenario
async def test_moving_the_cursor_does_not_change_its_reference(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path)
    await h.client.set_reference(h.cursor, SYS)
    await h.go_to(0)
    await h.settle()
    view = last_view(h, h.cursor)
    assert (view.at, view.reference) == (0, SYS)
    await h.close()


@scenario
async def test_a_missing_node_a_closed_cursor_and_an_unknown_cursor_are_typed_errors(
    tmp_path: Path,
) -> None:
    h = await Harness.create(tmp_path)
    other = await h.client.open(SYS)
    await h.client.close_cursor(other)
    with pytest.raises(NoSuchNode):
        await h.client.set_reference(h.cursor, 999)
    with pytest.raises(CursorClosed):
        await h.client.set_reference(other, SYS)
    with pytest.raises(NoSuchCursor):
        await h.client.set_reference(999, SYS)
    await h.settle()
    assert last_view(h, h.cursor).reference is None  # a refused call changed nothing
    await h.close()


@scenario
async def test_open_gives_the_new_cursor_no_reference(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path)
    await h.client.set_reference(h.cursor, SYS)
    other = await h.client.open(SYS)
    await h.settle()
    assert last_view(h, other).reference is None
    assert last_view(h, h.cursor).reference == SYS
    await h.close()


@scenario
async def test_reopen_gives_the_new_cursor_the_closed_cursors_reference(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path)
    kept = await h.client.open(SYS)
    bare = await h.client.open(SYS)
    await h.client.set_reference(kept, 0)
    await h.client.close_cursor(kept)
    await h.client.close_cursor(bare)
    new_kept = await h.client.reopen(kept)
    new_bare = await h.client.reopen(bare)
    await h.settle()
    assert last_view(h, new_kept).reference == 0
    assert last_view(h, new_bare).reference is None
    await h.close()


@scenario
async def test_the_reference_is_there_after_a_crash_and_restart(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path)
    await h.client.set_reference(h.cursor, SYS)
    await h.settle()
    await h.crash()
    await h.settle()
    assert last_view(h, h.cursor).reference == SYS
    assert h.snapshot().cursors[h.cursor].reference == SYS
    await h.close()
