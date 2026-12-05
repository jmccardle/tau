"""Keys typed ahead (D23 section 2): the keys and pastes a person types after asking for something
that may open dialogs, while none of those dialogs has the keyboard.

A request (a move, a `/` line) is a task that calls the session before it opens a dialog, and
between one dialog and the next (`/config` alone: the picker, the options, then their form); a
dialog it pushes takes the keyboard a message after it is mounted. A key typed in any of those gaps
went to the editor, or to a screen with nothing focused, and was lost. `KeysAhead` holds, in the
order typed, what comes while a request is on and the transcript's screen is on top, or while a
dialog is on top that is not ready yet. It gives it back to the dialog's field once the dialog says
it is `TauDialog.Ready`, or, when every request has ended (none needed a dialog, it was refused,
it failed, it was cancelled, its last dialog closed), to wherever the keyboard is then. Either way
a key lands where it would have landed had the person waited for the app. While a ready dialog
(or any other screen, such as the command palette) is on top, keys go to it as they come. Ctrl+C
and Ctrl+Q are never held: they act at once.
"""

from collections.abc import Callable
from typing import Any

from textual import events
from textual.app import App

from tau.tui._dialogs import TauDialog
from tau.tui._screens import TauScreen

UNHELD = frozenset({"ctrl+c", "ctrl+q"})
"""The keys that act at once, held or not: abort or quit (the app's priority bindings)."""

Typed = events.Key | events.Paste
"""What a person types: a key, or a bracketed paste."""


class KeysAhead:
    """What was typed while `app` holds it, in the order typed, and the requests on (`hold`)."""

    def __init__(self, app: App[Any]) -> None:
        self._app = app
        self._holds: set[object] = set()
        self._typed: list[Typed] = []

    def hold(self) -> Callable[[], None]:
        """A request has begun that may open dialogs: what is typed from now on, while none of
        them is ready on top, is held. Returns what ends the request's hold, for it to call when it
        knows it opens no more dialogs, or when it is done; calling it again does nothing. Once no
        request holds, what was held goes to where the keyboard is."""
        hold = object()
        self._holds.add(hold)

        def end() -> None:
            if hold in self._holds:
                self._holds.discard(hold)
                self._app.call_later(self.give)

        return end

    def _holding(self) -> bool:
        """Whether what is typed now waits: a dialog is on top that does not have the keyboard
        yet, or a request is on and nothing is over the transcript's screen (another screen, such
        as the command palette, has the keyboard)."""
        screen = self._app.screen
        if isinstance(screen, TauDialog):
            return not screen.ready
        return bool(self._holds) and isinstance(screen, TauScreen)

    def take(self, typed: Typed) -> bool:
        """Keep `typed` if typing is held now, or if something typed before it is (it stays
        behind it), and say whether it was kept."""
        if isinstance(typed, events.Key) and typed.key in UNHELD:
            return False
        if not (self._typed or self._holding()):
            return False
        self._typed.append(typed)
        return True

    async def give(self) -> None:
        """Hand what was held to the app, in the order typed, as if it came now, unless typing
        is still held (a dialog's `Ready` that is no longer on top, a request still on). A key
        that starts another request is held again by it, with what follows it."""
        if self._holding():
            return
        typed = sorted(self._typed, key=lambda t: t.time)  # the editor and the app may each hold
        self._typed = []
        for one in typed:
            again = (
                events.Key(one.key, one.character)
                if isinstance(one, events.Key)
                else events.Paste(one.text)
            )  # a new event: the one held may have been forwarded
            again.time = one.time
            await self._app.on_event(again)
