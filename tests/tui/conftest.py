"""The TUI suite runs in both Harness modes (D23 section 9): the app's client is local, then
remote over a real Unix socket (on Windows, which has none: over the HTTP edge). Passing in both
holds the app to the contract over the wire.

Every build runs each test local, and remote only the tests marked `wire`: those where the wire
changes something (a reconnect, a cut stream, a lost session, another client, a live reply, a
question's round trip, a retry). The others draw the same screen over a socket as without one, so
their remote run is marked `release` and runs before a tag (`scripts/check.sh --release`)."""

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from harness import Harness

HERE = Path(__file__).parent


@pytest.hookimpl(tryfirst=True)  # before `-m` deselects: the mark must be on the item by then
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        callspec = getattr(item, "callspec", None)
        if callspec is None or callspec.params.get("harness_mode") != "remote":
            continue
        if HERE in item.path.parents and item.get_closest_marker("wire") is None:
            item.add_marker(pytest.mark.release)


@pytest.fixture(autouse=True, params=["local", "remote"])
def harness_mode(request: pytest.FixtureRequest) -> Iterator[None]:
    wired = "http" if sys.platform == "win32" else "remote"
    Harness.mode = wired if request.param == "remote" else "local"
    yield
    Harness.mode = "local"
