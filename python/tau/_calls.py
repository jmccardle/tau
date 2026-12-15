"""What a client may do to the driver (D16 section 5): the calls a `LocalClient` makes.

`Calls` holds the driver's session, hub, questions and commands and implements each call of the
`Client` protocol, which documents them; a method here says only what it adds. A call acts for
the client that makes it (`by: Frontend(client)`), runs on the loop thread, publishes what it
changed, and wakes the pump (`frontend`). A client makes each one through `check`, which raises
once the driver has failed or stopped.
"""

from collections.abc import Awaitable, Callable, Collection, Generator, Sequence
from contextlib import AbstractContextManager, contextmanager
from typing import cast

from tau import trace
from tau._commands import CommandTable
from tau._config_layers import ModelCatalog
from tau._core import Author, Busy, CursorClosed, Image, ItemData, Node, NoSuchItem, Session
from tau._events import LiveDelta
from tau._hub import Feed, Hub
from tau._images import MAX_INPUT_IMAGES, ImageInput, count
from tau._protocols import Clock
from tau._questions import Questions
from tau._reopen import reopened
from tau._values import Context


def frontend(
    check: Callable[[], None], hub: Hub, poke: Callable[[], None]
) -> Callable[[], AbstractContextManager[None]]:
    """A call that changes the session: `check` first (it raises once the driver has failed or
    stopped: nothing is left to run what the call would start), then the change, then publish
    what changed and wake the pump."""

    @contextmanager
    def changing() -> Generator[None]:
        check()
        yield
        hub.sync()
        poke()

    return changing


class Calls:
    """The calls of the `Client` protocol, on a driver (the module docstring)."""

    def __init__(  # noqa: PLR0913, PLR0917 - what the calls need of the driver
        self,
        session: Session,
        clock: Clock,
        hub: Hub,
        questions: Questions,
        commands: CommandTable,
        catalog: Callable[[], ModelCatalog],
        *,
        changing: Callable[[], AbstractContextManager[None]],
        check: Callable[[], None],
        cancel: Callable[[int], None],
        catch_up: Callable[[int], Sequence[LiveDelta]],
        rest: Callable[[int], Awaitable[None]],
        left: Callable[[int], None],
        image_gate: Callable[[int, Sequence[Image]], str | None],
        aborted: Callable[[int, bool], None],
        reopened: Callable[[int, int], None],
    ) -> None:
        self.session = session
        self._clock = clock
        self._hub = hub
        self._questions = questions
        self.commands = commands
        self._catalog = catalog
        self._changing = changing
        self.check = check
        self._cancel = cancel  # core said a step's effect is to be cancelled: stop it
        self._catch_up = catch_up
        self._rest = rest
        self._image_gate = image_gate  # the image rule at a node (D30 section 6)
        self._leave = left  # a cursor's step was aborted or left: end the waits it has out
        self._aborted = aborted  # an abort, and whether the cursor was busy: `on_abort` is due
        self._reopened = reopened  # a reopen is done: `on_reopen` is due

    def connect(self, client: str, buffer: int) -> Feed:
        return self._hub.connect(client, buffer)

    def watch(self, feed: Feed, cursors: Collection[int]) -> None:
        self._hub.watch(feed, cursors, self._catch_up)

    def input(self, cursor: int, client: str, text: str, images: Sequence[ImageInput] = ()) -> int:
        with trace.span("driver", "input"), self._changing():
            found = self._images(cursor, images)
            return self.session.input(cursor, Author.Frontend(client), text, found)

    def send(self, cursor: int, client: str, text: str, images: Sequence[ImageInput] = ()) -> int:
        with trace.span("driver", "send"), self._changing():
            found = self._images(cursor, images)
            return self.session.send(cursor, Author.Frontend(client), text, found)

    def _images(self, cursor: int, inputs: Sequence[ImageInput]) -> list[Image]:
        """An input's images, with their bytes, held to the model of the cursor's branch by the
        image rule (D31): `ValueError` saying why they cannot go, `MissingImage` for a `sha256`
        the session does not hold. Nothing is added then."""
        if not inputs:
            return []
        self._at_most(len(inputs))
        images = [i.image() or self.session.tree.image_named(cast("str", i.sha256)) for i in inputs]
        return self.checked_images(cursor, images)

    @staticmethod
    def _at_most(found: int) -> None:
        if found > MAX_INPUT_IMAGES:
            raise ValueError(f"an input carries at most {MAX_INPUT_IMAGES} images, not {found}")

    def checked_images(self, cursor: int, images: Sequence[Image]) -> list[Image]:
        """`images` for an input to `cursor`, each with its bytes (one without them is the one the
        session keeps by its `sha256`: `MissingImage` if it keeps none), held to the model of the
        cursor's branch: `ValueError` saying why they cannot go, or for too many. What a
        `TreeHandle.send` with images meets (D32 section 4, TG-32), and a client's input too."""
        self._at_most(len(images))
        found = [
            i if i.data is not None else self.session.tree.image_named(i.sha256) for i in images
        ]
        problem = self._image_gate(self.session.cursor(cursor).at, found)
        if problem is not None:
            raise ValueError(f"{count(len(found))} not sent: {problem}")
        return found

    def step(self, cursor: int) -> None:
        with self._changing():
            self.session.step(cursor)

    def go_to(self, cursor: int, to: int, client: str) -> None:
        with self._changing():
            cancel = self.session.go_to(cursor, to, client, self._clock.now())
            self._left(cursor, cancel=cancel)

    def abort(self, cursor: int) -> None:
        """Also makes `on_abort` due (D32 section 4): at once for a cursor at rest, once it rests
        for a busy one. A close's abort is not one (`_abort_step`)."""
        with self._changing():
            busy = self.session.cursor(cursor).busy
            self._left(cursor, cancel=self.session.abort(cursor))
        self._aborted(cursor, busy)

    def _abort_step(self, cursor: int) -> None:
        with self._changing():
            self._left(cursor, cancel=self.session.abort(cursor))

    def remove_item(self, cursor: int, client: str, item: int) -> None:
        gone = NoSuchItem(
            f"item {item} is not pending on cursor {cursor}: "
            "it was delivered, or is being delivered"
        )
        with self._changing():
            held = next((i for i in self.session.cursor(cursor).items if i.id == item), None)
            if held is None:
                raise gone
            data = held.data
            if not (isinstance(data, ItemData.Input) and data.by == Author.Frontend(client)):
                raise PermissionError(f"item {item} was not added by {client}")
            try:
                self.session.remove_item(item)
            except NoSuchItem:  # a step is offering it to its pre_input hooks
                raise gone from None

    def _left(self, cursor: int, *, cancel: bool) -> None:
        """The cursor's step is aborted or left: stop its command, cancel the effect core said
        to cancel, and decline its open questions."""
        self.commands.stop(cursor)
        if cancel:
            self._cancel(cursor)
        self._questions.decline(cursor, busy=self.session.cursor(cursor).busy)
        self._leave(cursor)

    async def close_cursor(self, cursor: int) -> None:
        """Abort, wait for rest, close; again if the cursor woke in between. Each round waits
        for a rest, so this never spins. Raises `CursorClosed` if the cursor is already closed
        (the abort refuses it)."""
        while True:
            self._abort_step(cursor)
            try:
                await self._rest(cursor)
            except CursorClosed:  # another closer got there first: it is closed, as asked
                return
            try:
                with self._changing():
                    self.session.close_cursor(cursor)
                    self._questions.forget(cursor)
            except Busy:
                continue  # an item added since the rest woke it: abort what woke it
            return

    def reopen(self, cursor: int, client: str) -> int:
        return reopened(
            self.session,
            cursor,
            lambda at: self.open(at, client),
            lambda label, new: self.set_label(new, label),
            self.set_reference,
            self._reopened,
        )

    def set_reference(self, cursor: int, node: int | None) -> None:
        with self._changing():
            self.session.set_reference(cursor, node)

    def set_auto(self, cursor: int, on: bool) -> None:
        with self._changing():
            self.session.set_auto(cursor, on)

    def open(self, at: int, client: str) -> int:
        with self._changing():
            return self.session.open(at, Author.Frontend(client), self._clock.now())

    def add_item(self, to: int, data: ItemData) -> int:
        if isinstance(data, ItemData.Input):
            raise TypeError("an input item is added with `input` or `send`, not `add_item`")
        with self._changing():
            return self.session.add_item(to, data)

    def set_label(self, cursor: int, label: str) -> None:
        with self._changing():
            self.session.set_label(label, cursor)

    def remove_label(self, label: str) -> None:
        with self._changing():
            self.session.remove_label(label)

    def answer(self, client: str, question: int, value: object) -> None:
        self._questions.answer(
            client,
            question,
            value,
            lambda q: Context(self._catalog(), self.session, q.new_cursor),
        )

    def nodes(self, start: int, limit: int) -> list[Node]:
        if start < 0:
            raise ValueError(f"start is a node id, not {start}")
        if limit < 0:
            raise ValueError(f"limit is a count, not {limit}")
        tree = self.session.tree
        return [tree.node(i) for i in range(start, min(start + limit, len(tree)))]
