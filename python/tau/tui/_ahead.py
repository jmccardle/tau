"""Keys typed ahead (D23 section 2): the keys a person types after asking for a dialog and before
the dialog's field has the keyboard.

A dialog is opened by a task (Ctrl+O lists and probes the sessions first; a `/` line is parsed
first), and once it is pushed it takes the keyboard a message after it is mounted. A key typed in
either gap went to the editor, or to a screen with nothing focused, and was lost. `KeysAhead`
holds those keys and gives them back in the order they were typed: to the dialog's field once the
dialog says it is `TauDialog.Ready`, or, when the request ends without a dialog (none was needed,
it was refused, it failed, it was cancelled), to wherever the keyboard is then, the editor. Either
way a key lands where it would have landed had the person waited for the app. Ctrl+C and Ctrl+Q
are never held: they act at once.
"""

from collections.abc import Callable
from typing import Any

from textual import events
from textual.app import App

from tau.tui._dialogs import TauDialog

UNHELD = frozenset({"ctrl+c", "ctrl+q"})
"""The keys that act at once, held or not: abort or quit (the app's priority bindings)."""


class KeysAhead:
    """The keys typed while `app` has a dialog on its way, in the order typed, and the one hold
    that is on (`hold`), if any. A pushed `TauDialog` that is not yet ready holds keys too, with
    no hold asked for."""

    def __init__(self, app: App[Any]) -> None:
        self._app = app
        self._hold: object | None = None
        self._keys: list[events.Key] = []

    def hold(self) -> Callable[[], None]:
        """Hold the keys typed from now on (or go on holding, if a hold is on): the app has
        committed to a request that may open a dialog. Returns what ends this hold, for the
        request to call when it is done or knows it opens none; the held keys then go to where
        the keyboard is. A hold that a dialog's `Ready` ended already, or another, is not ended
        by it."""
        if self._hold is None:
            self._hold = object()
        hold = self._hold

        def end() -> None:
            self._app.call_later(self.give, hold)

        return end

    def take(self, key: events.Key) -> bool:
        """Keep `key` if keys are held now, and say whether it was kept."""
        if key.key in UNHELD:
            return False
        screen = self._app.screen
        pending = isinstance(screen, TauDialog) and not screen.ready
        if self._hold is None and not pending:
            return False
        self._keys.append(key)
        return True

    async def give(self, hold: object | None = None) -> None:
        """End the hold and hand the keys held to the app, in the order typed, as if they came
        now: `hold` is the one to end (`None`: whichever is on, as a dialog's `Ready` does). A
        key that starts another request is held again by it, with the keys after it."""
        if hold is not None and hold is not self._hold:
            return
        keys = sorted(self._keys, key=lambda k: k.time)  # the editor and the app may each hold some
        self._hold, self._keys = None, []
        for key in keys:
            again = events.Key(key.key, key.character)  # the one held may have been forwarded
            again.time = key.time
            await self._app.on_event(again)
