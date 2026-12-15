"""What a client hears (D16 section 5): live deltas, and the state of the session in whole.

A provider's `sample` stream yields deltas (no cursor: the provider does not know which
cursor it serves), and a running tool reports `ToolProgress` through its `progress` callback.
The driver wraps each as a `Live` naming the cursor. Everything else a client hears is state
sent whole whenever it changes: `CursorView` per open cursor (or `CursorGone` once it is closed),
`Labels`, the command forms (`Commands`), the nodes `Appended`, and a `Notice` for one client. A
stream opens with `Commands`, a `CursorView` per open cursor, a `CursorGone` per closed one, and
`Labels`. Every event
is a plain frozen value, compared by value. A `CursorView` holds its questions' schemas, which
are dicts, so it is not hashable: a frontend keys on `cursor`, not on the event.
"""

from dataclasses import dataclass
from typing import Literal, get_args

from tau._core import Ending, Item, Node
from tau._values import Form, Json


@dataclass(frozen=True)
class TextDelta:
    """Text of the reply arriving."""

    text: str


@dataclass(frozen=True)
class ThinkingDelta:
    """Thinking text arriving."""

    text: str


@dataclass(frozen=True)
class CallNamed:
    """A call begins forming: call number `index` in this reply, with its `id` and tool."""

    index: int
    id: str
    tool: str


@dataclass(frozen=True)
class CallArgs:
    """More of call `index`'s argument text (`args_raw`)."""

    index: int
    text: str


@dataclass(frozen=True)
class ToolProgress:
    """A running call showing partial output: `text` is new output since the last
    `ToolProgress` of the same call, not the whole so far. The call is named by `node`, the
    batch's node (the `Assistant` node holding the call), and `call_id`: a server may reuse
    ids across batches, so the id alone does not say which call. Only the driver makes one (a
    tool calls its `progress`); a provider cannot yield one. What the call saves is its
    `Outcome`, never this."""

    node: int
    call_id: str
    text: str


@dataclass(frozen=True)
class Retrying:
    """A provider is waiting to try the sample again (D24 section 4): this is retry `attempt` of
    `attempts`, after `seconds`, because the last try failed with `reason`. It is no part of the
    reply: it says what the sample is doing now, and the next delta (or the end of the sample)
    replaces it. A client that starts watching during the wait is told it, with the seconds left."""

    attempt: int
    attempts: int
    seconds: float
    reason: str


Delta = TextDelta | ThinkingDelta | CallNamed | CallArgs | Retrying
"""What a provider yields while a part is still arriving, and `Retrying` while it waits to try
again."""
LiveDelta = Delta | ToolProgress
"""What a `Live` carries: a provider's delta, or a tool's progress."""


@dataclass(frozen=True)
class Live:
    """A delta, on the cursor whose sample or tool call produced it. Never in the tree: a client
    draws it as a layer over the cursor. Only a client watching the cursor hears it."""

    cursor: int
    delta: LiveDelta


@dataclass(frozen=True)
class OpenQuestion:
    """A question an extension asked and nobody has answered: `id` (what `answer` names), whom
    it is for (`to`: a client id, `None` for anyone), the `extension` that asked, what it asks,
    and the JSON Schema of the answer."""

    id: int
    to: str | None
    extension: str
    text: str
    schema: Json


@dataclass(frozen=True)
class HookFailure:
    """A cursor hook of `extension` raised, or broke its contract, at hook `point`
    (`"pre_step"`, `"post_step"`, ...). `error` is `"Type: msg"`, the text a `post_step` hook
    sees in `Ending.Failed`."""

    extension: str
    point: str
    error: str


@dataclass(frozen=True)
class CursorView:
    """One cursor as a client sees it, whole: where it is (`at`), whether a step is running
    (`busy`), `auto`-step, its open `questions` (oldest first), its pending `items` (an
    `ItemData.Input` says who wrote it: its `by`), and how its last step ended (`ending`) with the
    `hook_error` that ended it, if a cursor hook failed in
    it. Both are `None` from the start of a step until it ends, and after a reload. `model` is the
    qualified name of the model the cursor's branch is on (what its next sample uses), `None` if
    none is configured (no `Config` below the nearest unset one names one, D39; a client shows
    it as unset) or one is unreadable (a sample says which). `shown` is
    what each extension shows on the cursor (`Cursor.show`), as `(extension, text)` pairs in
    extension-name order; it is not in the log, so it is empty after a reload. `reference` is the
    node the cursor's reference is set to, `None` if it has none (D39)."""

    cursor: int
    at: int
    busy: bool
    auto: bool
    questions: tuple[OpenQuestion, ...]
    items: tuple[Item, ...]
    ending: Ending | None
    hook_error: HookFailure | None
    model: str | None
    shown: tuple[tuple[str, str], ...]
    reference: int | None


@dataclass(frozen=True)
class CursorGone:
    """Cursor `cursor` is closed (D17): a client drops its view of it. `at` is the node it was
    last at, for restarting (`reopen`). A cursor has one state event at a time: its `CursorView`
    while open, this after it closes. Labels may still name it: they are its restart record."""

    cursor: int
    at: int


@dataclass(frozen=True)
class Labels:
    """Every label and the cursor it is on, in label order."""

    labels: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class Appended:
    """Nodes added to the tree, in id order, bodies included."""

    nodes: tuple[Node, ...]


NoticeLevel = Literal["info", "warning", "error"]
"""How loud a `Notice` is (D32 section 2). `info`: for the record, nothing needs doing.
`warning`: the session went on, but not quite as asked, or it costs (a fallback was taken,
something was skipped, a limit is near). `error`: what a client asked for was not done (an input
refused), or an extension's work failed."""

NOTICE_LEVELS: tuple[str, ...] = get_args(NoticeLevel)


def notice_level(level: object) -> NoticeLevel:
    """`level` if it is a `NoticeLevel`; `ValueError` naming the levels otherwise."""
    if level not in NOTICE_LEVELS:
        raise ValueError(f"a notice's level is one of {list(NOTICE_LEVELS)}, not {level!r}")
    return level  # type: ignore[return-value]


@dataclass(frozen=True)
class Notice:
    """A message for one client, or for all of them: a handle's `tell` (to every client unless
    it names one), a command's progress, or an input a hook refused (to its author). `cursor` is
    the cursor it is about (`None`: the session), `extension` the extension that said it (`None`:
    τ itself), filled in from the handle, never by the caller, and `level` how loud it is."""

    text: str
    cursor: int | None = None
    extension: str | None = None
    level: NoticeLevel = "info"


@dataclass(frozen=True)
class Commands:
    """Every command's form, and `config`'s when some extension has options: exactly what
    `Client.commands()` returns now (D32 section 3). Sent whole whenever that changes (an
    extension's start, a reload, a skill file rescanned, `TreeHandle.reassemble`), and first in a
    stream's snapshot, so a client keeps the last one and never polls. It also says that the
    options forms a client holds may be stale: read them again from `options()` when next shown;
    and so may its `models()`: it is sent too when the driver's catalog changed what `models()`
    answers (D32 section 8), with the forms as they are."""

    forms: tuple[Form, ...]


Event = Live | Commands | CursorView | CursorGone | Labels | Appended | Notice
"""Everything a `Client`'s stream yields: a live event (never saved) or one of the saved ones."""


class CutOff(ConnectionError):
    """The stream of a client that fell too far behind ended: its `Appended` and `Notice` backlog
    passed the buffer. Like every stream that ends in error, it is a `ConnectionError`: connect
    again for a fresh snapshot."""
