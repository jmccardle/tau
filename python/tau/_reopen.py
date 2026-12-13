"""`reopen` (D17): one function for a client's call and an extension's."""

from collections.abc import Callable

from tau._core import NoSuchCursor, Session


def reopened(  # noqa: PLR0913, PLR0917 - what a reopen does, as whoever reopens
    session: Session,
    cursor: int,
    open: Callable[[int], int],
    set_label: Callable[[str, int], None],
    set_reference: Callable[[int, int | None], None],
    told: Callable[[int, int], None],
) -> int:
    """`reopen`, for whoever opens and labels as themselves: open a cursor at the closed
    `cursor`'s last node, move each of its labels onto it, and give it the closed cursor's
    reference (D39); then `told(new, cursor)` (`on_reopen` is due). `ValueError` if `cursor` is
    open, `NoSuchCursor` if it was never opened."""
    closed = dict(session.closed())
    if cursor in session.cursors():
        raise ValueError(f"cursor {cursor} is open")
    if cursor not in closed:
        raise NoSuchCursor(f"no cursor {cursor}")
    new = open(closed[cursor])
    for label, on in session.labels():
        if on == cursor:
            set_label(label, new)
    reference = session.reference(cursor)
    if reference is not None:
        set_reference(new, reference)
    told(new, cursor)
    return new
