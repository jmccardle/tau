"""The behavior suite runs four times (D21 section 9, D29): with the `Harness`'s clients local,
then remote over a real Unix socket, then remote over the HTTP edge (passing in all three is the
wire's exit test), then local on a loop with `asyncio.eager_task_factory`, which Textual
installs: a task starts running inside `create_task`. A test of something a wire cannot carry
(an object dropped without `close`, an exception's `__cause__`) is marked `local_only("why")`,
and `tests/serve` has the wire's own test.

Every build runs the first two (local, and remote over the socket); the HTTP edge and the eager
loop are marked `release` and run before a tag (`scripts/check.sh --release`)."""

import sys
from collections.abc import Iterator

import pytest
from harness import Harness


@pytest.fixture(
    autouse=True,
    params=[
        "local",
        "remote",
        pytest.param("http", marks=pytest.mark.release),
        pytest.param("eager", marks=pytest.mark.release),
    ],
)
def harness_mode(request: pytest.FixtureRequest) -> Iterator[None]:
    skip = request.node.get_closest_marker("local_only")
    wired = request.param in ("remote", "http")
    if wired and skip is not None:
        pytest.skip(f"local clients only: {skip.args[0]}")
    if request.param == "remote" and sys.platform == "win32":
        pytest.skip("Windows: no Unix socket to run remote over (D21); `http` runs the wire there")
    Harness.mode = "local" if request.param == "eager" else request.param
    Harness.eager = request.param == "eager"
    yield
    Harness.mode = "local"
    Harness.eager = False
