"""A cursor's reference (D39 §1) through the public API: `Session.set_reference`,
`Session.reference`, `CursorState.reference`; none by default, kept by a closed cursor, saved
and replayed, copied by no fork, and the log's version raised only once a reference is held."""

from pathlib import Path

import pytest

import tau
from tau import Author, Body, Session


def new(directory: Path | None = None) -> tuple[Session, int]:
    session = Session.create(None, "sys", 0, directory)
    return session, session.cursors()[0]


def to_rest(session: Session, cursor: int) -> None:
    """Answer the cursor's hook jobs, changing nothing, until it rests."""
    while isinstance(session.next_job(cursor), tau.Job.Hooks):
        session.answer(cursor, tau.Answer.Hooks(None, None), 1)
    assert session.next_job(cursor) == tau.Job.Rest()


def _version(directory: Path) -> int:
    return int.from_bytes((directory / "log").read_bytes()[8:12], "little")


def test_a_cursor_has_no_reference_until_one_is_set_and_can_be_cleared() -> None:
    session, cursor = new()
    assert session.reference(cursor) is None
    assert session.cursor(cursor).reference is None
    at = session.cursor(cursor).at
    session.set_reference(cursor, 0)
    assert session.reference(cursor) == 0
    assert session.cursor(cursor).reference == 0
    assert session.cursor(cursor).at == at, "setting a reference moves nothing"
    assert "reference: Some(0)" in repr(session.cursor(cursor))
    other = session.open(at, Author.Core(), 1)
    assert session.reference(other) is None, "a new cursor copies no one's"
    session.set_reference(cursor, None)
    assert session.reference(cursor) is None


def test_a_bad_reference_is_refused_and_changes_nothing() -> None:
    session, cursor = new()
    with pytest.raises(tau.NoSuchNode):
        session.set_reference(cursor, 99)
    with pytest.raises(tau.NoSuchCursor):
        session.set_reference(7, 0)
    with pytest.raises(tau.NoSuchCursor):
        session.reference(7)
    assert session.reference(cursor) is None


def test_a_closed_cursor_keeps_its_reference_and_takes_no_other() -> None:
    session, cursor = new()
    other = session.open(session.cursor(cursor).at, Author.Core(), 1)
    session.set_reference(other, 0)
    to_rest(session, other)  # opening woke it
    session.close_cursor(other)
    assert session.reference(other) == 0
    with pytest.raises(tau.CursorClosed):
        session.set_reference(other, None)
    assert session.reference(other) == 0


def test_a_reference_is_saved_and_reloaded(tmp_path: Path) -> None:
    """A new session's log is the newest version from the start (its root is an unset `Config`,
    D39); the store's own tests hold an older log, which a reference raises only to 4."""
    directory = tmp_path / "s"
    session, cursor = new(directory)
    other = session.open(session.cursor(cursor).at, Author.Core(), 1)
    session.set_reference(other, None)  # already none: nothing written
    assert _version(directory) == 5, "an unset root: an older build refuses it by name"
    session.set_reference(cursor, 1)
    session.set_reference(other, 0)
    to_rest(session, other)  # opening woke it
    session.close_cursor(other)
    assert _version(directory) == 5
    session.close()
    loaded = Session.load(directory)
    assert loaded.reference(cursor) == 1
    assert loaded.reference(other) == 0, "a closed cursor's too"
    loaded.set_reference(cursor, None)
    loaded.close()
    assert Session.load(directory).reference(cursor) is None


def test_a_fork_copies_no_reference() -> None:
    session, cursor = new()
    at = session.append(session.cursor(cursor).at, Body.User("hi"), Author.Core(), 1)
    session.set_reference(cursor, at)
    copy = session.fork(at, 2)
    [first] = copy.cursors()
    assert copy.reference(first) is None
