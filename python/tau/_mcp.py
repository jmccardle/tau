"""`Mcp`: the built-in extension, off by default, that gives the model the tools of the MCP
servers the user configured (D24 section 12; the files are `_mcp_config`'s).

With no server configured it starts nothing and offers nothing. Otherwise its `start` starts
every server at once (a stdio process, or an HTTP session), shakes hands and lists each one's
tools, and returns when all are ready, so the first step already has them. Each tool is offered
as `mcp__SERVER__TOOL` (characters outside `[A-Za-z0-9_-]` in the tool's name become `_`; at most
64 characters), described and typed as the server lists it, and goes through `permissions` like
any other (`mcp__SERVER` in a rule names every tool of that server).

**A server that fails to start is a warning** (as an unloadable skill is): a spawn error, a
failed handshake or tool list, or a server still starting when the start's time is up (the D32
start timeout less `_MARGIN`) is skipped, and τ starts without it. Each, and each file or server
the configuration skipped, is said on stderr at the start, listed by `/mcp` (`failed: why`), and
told as an `error` notice, which stands: a client that connects later still gets it (a start runs
before any client is connected). A slow first start (`npx` downloading its package) is given
`extensions.mcp.start_timeout`.

**While it runs**: a server that lists its tools again (`notifications/tools/list_changed`) is
listed again and the tools reassembled (clients get `Commands`); one that exits is told to
clients as an `error` notice, and its tools answer `Err` naming the exit until τ restarts. A call
that is cancelled (an abort) sends the server `notifications/cancelled`. `/mcp` lists the
servers, their state and their tools.

**Signing in** (D24 section 13; `_mcp_auth`, `_mcp_oauth`). An HTTP server that answers 401
and has no `Authorization` in its `headers` is listed as needing authorization, and a `warning`
says so. `/mcp_login SERVER` signs the person in with OAuth, asking through its cursor (a device
code, or an address to open and, when the browser is not on τ's machine, the address it ends on
to paste back), keeps the tokens in `$TAU_HOME/mcp-auth.json`, and starts the server: its tools
are offered from the next sample. A later τ starts it with the kept tokens, renewing them when
the server refuses them. `/mcp_logout SERVER` forgets the tokens and stops the server.

A result's `text` blocks are the call's text; `image` blocks its images (D30); a `resource` with
text adds that text; anything else is a line saying what was left out. A result with no text but
`structuredContent` is that JSON. `isError` makes it an `Err`.
"""

import asyncio
import base64
import binascii
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from tau._commands import CommandFailed
from tau._core import Image, Outcome
from tau._events import NoticeLevel
from tau._handles import Cursor, TreeHandle
from tau._mcp_auth import FILE as AUTH_FILE
from tau._mcp_auth import Authorization, SignInCancelled, TokenStore, sign_in
from tau._mcp_client import McpClient, McpError, McpExited, McpSignIn, McpStartError, McpTool
from tau._mcp_config import (
    PROJECT_FILES,
    USER_FILE,
    McpConfigError,
    McpOAuth,
    McpServer,
    servers,
)
from tau._mcp_oauth import OAuthError
from tau._process_start import finish
from tau._protocols import Tool
from tau._startup import LoadedConfig

NAME = "mcp"
PREFIX = "mcp__"
NAME_LIMIT = 64
CONFIG_VARIABLE = "TAU_MCP_CONFIG"
"""The environment variable naming more MCP files (separated by `os.pathsep`), nearest of all: for
a program that starts τ with servers of its own (an editor's, through tau-acp)."""

__all__ = ["Mcp", "McpConfigError", "McpOAuth", "McpServer", "McpStartError", "tau_name"]


def tau_name(server: str, tool: str) -> str:
    """The τ name of an MCP tool: `mcp__SERVER__TOOL`, the tool's name reduced to
    `[A-Za-z0-9_-]`."""
    return f"{PREFIX}{server}__{re.sub(r'[^A-Za-z0-9_-]', '_', tool)}"


class _ServerTool:
    """One MCP tool as a τ tool."""

    def __init__(
        self, client: McpClient, tool: McpTool, name: str, schema: Mapping[str, object]
    ) -> None:
        self._client = client
        self._tool = tool.name
        self.name = name
        self.description = tool.description
        self.parameters = schema

    async def call(self, args_raw: str) -> Outcome:
        try:
            arguments: object = json.loads(args_raw) if args_raw.strip() else {}
        except ValueError as e:
            return Outcome.Err(f"the arguments are not JSON: {e}")
        if not isinstance(arguments, dict):
            return Outcome.Err("the arguments must be a JSON object")
        server = self._client.name
        try:
            result = await self._client.call(self._tool, cast("dict[str, object]", arguments))
            relisting = self._client.relisting
            if relisting is not None:  # the call changed the list: the next sample has it
                await asyncio.gather(asyncio.shield(relisting), return_exceptions=True)
            return outcome(result)
        except McpExited as e:
            return Outcome.Err(f"{e}; its tools answer this until τ restarts")
        except McpError as e:
            return Outcome.Err(f"MCP server {server}: {e}")


def outcome(result: Mapping[str, Any]) -> Outcome:
    """A `tools/call` result as the call's outcome (the module's docstring says how)."""
    content: object = result.get("content") or []
    if not isinstance(content, list) or not all(
        isinstance(b, dict) for b in cast("list[object]", content)
    ):
        return Outcome.Err(f"the MCP server returned a malformed result: content {content!r:.80}")
    lines: list[str] = []
    images: list[Image] = []
    for block in cast("list[dict[str, Any]]", content):
        _block(block, lines, images)
    structured = result.get("structuredContent")
    if not any(b.get("type") == "text" for b in cast("list[dict[str, Any]]", content)) and (
        structured is not None
    ):
        lines.insert(0, json.dumps(structured))
    text = "\n".join(lines)
    if result.get("isError"):
        return Outcome.Err(text or "the tool reported an error")
    return Outcome.Ok(text, images)


def _block(block: Mapping[str, Any], lines: list[str], images: list[Image]) -> None:
    kind = block.get("type")
    if kind == "text":
        lines.append(str(block.get("text", "")))
    elif kind == "image":
        mime = block.get("mimeType", "image")
        try:
            images.append(Image(base64.b64decode(str(block.get("data", "")), validate=True)))
        except (ValueError, binascii.Error) as e:
            lines.append(f"[{mime} image left out: {e}]")
    elif kind == "resource" and isinstance(block.get("resource"), dict):
        resource = cast("dict[str, Any]", block["resource"])
        if isinstance(resource.get("text"), str):
            lines.append(resource["text"])
        else:
            lines.append(f"[resource {resource.get('uri', '')} left out: it is not text]")
    elif kind == "resource_link":
        lines.append(f"[resource link: {block.get('uri', '')}]")
    else:
        lines.append(f"[{kind} content left out: τ tool results are text and images]")


def _read(path: Path, *, named: bool, problems: list[str]) -> bytes | None:
    """A file's bytes; `None` for none. One that cannot be read is a problem (it is skipped), but
    a file `TAU_MCP_CONFIG` names must be there and readable: the program that named it made a
    mistake, so `McpConfigError`."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        if named:
            raise McpConfigError(f"{path}: no such file ({CONFIG_VARIABLE} names it)") from None
        return None
    except OSError as e:
        if named:
            raise McpConfigError(f"{path}: cannot be read ({e.strerror})") from None
        problems.append(f"{path}: cannot be read ({e.strerror})")
        return None


_Started = tuple[McpClient, list[McpTool]]
"""A server started, and the tools it listed."""
_KILL_GRACE = 0.2  # a server stopped before its handshake ended has nothing to save
_MARGIN = 1.5  # what the extension's own start timeout leaves for stopping the slow servers


class Mcp:
    """The `mcp` built-in: the configured MCP servers' tools, while it is started. `warnings`
    are the files and servers its configuration skipped; `failed` the servers that did not
    start, each with why (both filled by `start`, and told to clients when they connect).
    `auth_file` is the token file the sign-ins are kept in (`None`: in memory, for as long as
    this object lives)."""

    name = NAME

    def __init__(
        self,
        servers: Sequence[McpServer],
        cwd: Path,
        *,
        warnings: Sequence[str] = (),
        start_timeout: float | None = None,
        auth_file: Path | None = None,
    ) -> None:
        self.servers = tuple(servers)
        self.warnings = tuple(warnings)
        self.failed: dict[str, str] = {}
        self._cwd = cwd
        self._within = _deadline(start_timeout)
        self._clients: dict[str, McpClient] = {}
        self._listed: dict[str, list[McpTool]] = {}  # by server, as each lists them
        self._tools: dict[str, list[_ServerTool]] = {}
        self._tree: TreeHandle | None = None
        self._store = TokenStore(auth_file)
        self._authorizations = {
            s.name: Authorization(s, self._store) for s in self.servers if s.transport == "http"
        }
        self.commands = (self.mcp, self.mcp_login, self.mcp_logout)

    @classmethod
    def of(cls, loaded: LoadedConfig, cwd: Path) -> "Mcp":
        """The extension for the files `loaded` can read: `$TAU_HOME/mcp.json`, the trusted
        project's `.mcp.json` and `.tau/mcp.json` as approved, then each file `TAU_MCP_CONFIG`
        names. A file or server that cannot be used is skipped and named in `warnings`;
        `McpConfigError` only for a file `TAU_MCP_CONFIG` names that cannot be read."""
        problems: list[str] = []
        user = loaded.home / USER_FILE
        files: list[tuple[str, bytes | None]] = [
            (str(user), _read(user, named=False, problems=problems))
        ]
        project = loaded.project
        if project is not None:
            files += [(str(project.root / p), project.mcp_files.get(p)) for p in PROJECT_FILES]
        named = loaded.environ.get(CONFIG_VARIABLE, "")
        for path in (cwd / p for p in named.split(os.pathsep) if p):
            files.append((str(path), _read(path, named=True, problems=problems)))
        found, skipped = servers(files, loaded.environ)
        warnings = [f"warning: {p} (skipped)" for p in [*problems, *skipped]]
        start = loaded.catalog.timeouts.get(NAME, (None, None))[0]
        return cls(
            found,
            cwd,
            warnings=warnings,
            start_timeout=start,
            auth_file=loaded.home / AUTH_FILE,
        )

    @property
    def tools(self) -> tuple[Tool, ...]:
        """Every running server's tools, in server name order."""
        return tuple(t for name in sorted(self._tools) for t in self._tools[name])

    async def start(self, tree: TreeHandle) -> None:
        """Start every server at once and list its tools, each within the start's time. A server
        that fails or is too slow, and a tool that cannot be named, are reported (stderr, and an
        `error` notice each that every client gets when it connects); what the configuration
        skipped is in `warnings`, which the start printed, and is told the same way. The rest
        start, and so does τ."""
        self._tree = tree
        for warning in self.warnings:  # the start printed them; clients hear them from here
            tree.tell(warning, level="error")
        for authorization in self._authorizations.values():
            authorization.load()
        tasks = {s.name: asyncio.ensure_future(self._start_one(s)) for s in self.servers}
        try:  # until the servers are kept, a cancellation (or a failure) is theirs to end
            await _settle(list(tasks.values()), self._within)
            started = self._sort(tasks)
            self._clients = {client.name: client for client, _ in started}
        except BaseException as failure:
            if (error := await _abandon(list(tasks.values()))) is not None:
                raise failure from error
            raise
        self._tools = _named(started, self._report)
        self._listed = {c.name: tools for c, tools in started}
        for client, _ in started:
            self._watch(client)

    def _sort(self, tasks: "dict[str, asyncio.Task[_Started]]") -> "list[_Started]":
        """The servers that started, in configuration order; each one that did not is in
        `failed` and reported."""
        started: list[_Started] = []
        for server in self.servers:
            task = tasks[server.name]
            why = _why_not(task, server, self._within)
            if why is None:
                started.append(task.result())
                continue
            self.failed[server.name] = why
            error = None if task.cancelled() else task.exception()
            if isinstance(error, McpSignIn) and server.name in self._signing_in():
                # not broken: it waits for the person
                self._report(f"{why}; τ starts without it", level="warning")
            else:
                self._report(f"{why}; τ starts without it")
        return started

    def _watch(self, client: McpClient) -> None:
        client.on_change = lambda: self._changed(client)
        client.on_exit = self._exited

    def _report(self, text: str, level: NoticeLevel = "error") -> None:
        """Say `text` on stderr now, and as a notice of `level` to every client (one told during
        `start` reaches each client when it connects)."""
        print(f"tau: mcp: {text}", file=sys.stderr)
        if self._tree is not None:
            self._tree.tell(text, level=level)

    async def _start_one(self, server: McpServer) -> "_Started":
        client = await McpClient.start(
            server,
            self._cwd,
            cancel_grace=_KILL_GRACE,
            authorization=self._authorizations.get(server.name),
        )
        try:
            return client, await client.tools()
        except McpError as e:
            await client.stop()
            raise McpStartError(f"MCP server {server.name}: {e}") from None
        except BaseException:
            await client.stop(grace=_KILL_GRACE)
            raise

    def _changed(self, client: McpClient) -> None:
        if self._tree is not None and client.name in self._clients:
            client.relisting = self._tree.spawn(self._relist(client))

    async def _relist(self, client: McpClient) -> None:
        """List `client`'s tools again and reassemble; a failure is the task's (an `error`
        notice from `mcp`)."""
        try:
            tools = await client.tools()
        finally:
            client.relisting = None
        listed = {**self._listed, client.name: tools}
        self._tools = _named(
            [(self._clients[n], ts) for n, ts in sorted(listed.items())], self._report
        )
        self._listed = listed
        assert self._tree is not None
        self._tree.reassemble()
        count = len(self._tools.get(client.name, []))
        self._tree.tell(f"MCP server {client.name} listed its tools again: {count} tools")

    def _exited(self, why: str) -> None:
        if self._tree is None:
            return
        try:
            self._tree.tell(f"{why}; its tools answer an error until τ restarts", level="error")
        except Exception as e:  # the handle is gone: say it where it can be seen
            print(f"tau: mcp: {why} ({type(e).__name__})", file=sys.stderr)

    async def stop(self) -> None:
        """Stop every server."""
        await self._stop_all()
        self._tree = None

    async def _stop_all(self) -> None:
        clients = list(self._clients.values())
        self._clients = {}
        self._listed = {}
        self._tools = {}
        await asyncio.gather(*(c.stop() for c in clients), return_exceptions=True)

    async def _restart(self, server: McpServer) -> int:
        """Start `server` (again), and offer its tools from the next sample: how many it has.
        `McpStartError` if it does not start; it is then as a server that failed at the start."""
        await self._drop(server.name)
        try:
            client, tools = await self._start_one(server)
        except McpStartError as e:
            self.failed[server.name] = str(e)
            raise
        self.failed.pop(server.name, None)
        self._clients[server.name] = client
        self._listed[server.name] = tools
        self._watch(client)
        self._assemble()
        return len(self._tools.get(server.name, []))

    async def _drop(self, name: str) -> None:
        """Stop the server `name` if it runs; its tools are no longer offered."""
        client = self._clients.pop(name, None)
        self._listed.pop(name, None)
        if client is not None:
            await client.stop()
            self._assemble()

    def _assemble(self) -> None:
        self._tools = _named(
            [(self._clients[n], ts) for n, ts in sorted(self._listed.items())], self._report
        )
        if self._tree is not None:
            self._tree.reassemble()

    def _signing_in(self) -> dict[str, Authorization]:
        """The servers a sign-in applies to: the HTTP servers whose `headers` do not set
        `Authorization`."""
        return {n: a for n, a in self._authorizations.items() if not a.fixed}

    def _signs_in(self, name: str) -> McpServer:
        """The server `name` (or, for `""`, the one server waiting for a sign-in), which must be
        one a sign-in applies to; `CommandFailed` saying why it is not."""
        if not name:
            waiting = sorted(n for n, a in self._authorizations.items() if a.needed)
            if len(waiting) != 1:
                raise CommandFailed(
                    "name the server: "
                    + (", ".join(waiting) if waiting else "none is waiting for a sign-in")
                )
            name = waiting[0]
        server = next((s for s in self.servers if s.name == name), None)
        if server is None:
            raise CommandFailed(f"no MCP server {name!r} is configured (/mcp lists them)")
        if server.name not in self._signing_in():
            raise CommandFailed(
                f"MCP server {name} takes no sign-in: "
                + (
                    "its `headers` set Authorization"
                    if server.transport == "http"
                    else "it is a stdio server"
                )
            )
        return server

    async def mcp_login(
        self,
        cursor: Cursor,
        server: Annotated[str, "the server's name; none: the one that needs a sign-in"] = "",
        how: Annotated[
            Literal["auto", "device", "browser"],
            "a device code, the browser, or whichever the server offers",
        ] = "auto",
    ) -> str:
        """Sign in to an MCP server with OAuth, and start it."""
        found = self._signs_in(server)
        try:
            await sign_in(cursor.ask, found, self._authorizations[found.name], how)
        except SignInCancelled:
            raise CommandFailed(f"the sign-in to MCP server {found.name} was cancelled") from None
        except OAuthError as e:
            raise CommandFailed(f"MCP server {found.name}: {e}") from None
        try:
            count = await self._restart(found)
        except McpStartError as e:
            raise CommandFailed(f"signed in, but {e}") from None
        return f"signed in to MCP server {found.name}: {count} tools"

    async def mcp_logout(self, server: Annotated[str, "the server's name"]) -> str:
        """Forget the sign-in to an MCP server, and stop it."""
        found = self._signs_in(server)
        await self._drop(found.name)  # while its token is still the one the server knows
        try:
            had = await self._authorizations[found.name].sign_out()
        except OAuthError as e:
            self.failed[found.name] = f"MCP server {found.name}: stopped; the sign-out failed ({e})"
            raise CommandFailed(f"MCP server {found.name}: {e}") from None
        self.failed[found.name] = f"MCP server {found.name}: signed out (/mcp_login {found.name})"
        return (
            f"signed out of MCP server {found.name}"
            if had
            else f"MCP server {found.name} had no sign-in"
        )

    def mcp(self) -> str:
        """List the MCP servers, whether each runs, and their tools."""
        if not self.servers and not self.warnings:
            return "no MCP servers are configured (mcp.json in TAU_HOME, .mcp.json in a project)"
        lines: list[str] = []
        for server in self.servers:
            client = self._clients.get(server.name)
            if server.name in self.failed:
                state = f"failed: {self.failed[server.name]}"
            else:
                state = "not started" if client is None else (client.exited or "running")
            lines.append(f"{server.name} ({server.transport}: {server.shown()}): {state}")
            lines += [f"  {t.name}" for t in self._tools.get(server.name, [])]
        return "\n".join([*lines, *self.warnings])


def _deadline(start_timeout: float | None) -> float:
    """How long the servers may take to start: the extension's start timeout (D32) less what
    stopping the slow ones takes, so a slow server is mcp's to report, not a failed start."""
    whole = start_timeout or _default_start()
    return whole - _MARGIN if whole > 2 * _MARGIN else whole / 2


def _default_start() -> float:
    from tau._lifecycle import START_TIMEOUT  # noqa: PLC0415 - it imports the built-ins

    return START_TIMEOUT


async def _settle(tasks: "list[asyncio.Task[_Started]]", within: float) -> None:
    """Wait `within` seconds for the server starts, then cancel each still under way and wait
    for it to end (it stops what it started). `asyncio.wait`, not `gather`, both times: a
    cancellation of this wait must not cancel the starts again, least of all mid-cleanup."""
    if not tasks:
        return
    _, slow = await asyncio.wait(tasks, timeout=within)
    for task in slow:
        task.cancel()
    if slow:
        await asyncio.wait(slow)


async def _abandon(tasks: "list[asyncio.Task[_Started]]") -> BaseException | None:
    """End the server starts of a `start` that was cancelled (or failed) before it kept the
    servers: `asyncio.wait` leaves them running. A start still under way is cancelled, unless it
    was already (by the start's timeout: cancelling it again would interrupt its cleanup); each is
    waited for, and a server that had started is stopped. All of it to the end, through further
    cancellations (`finish`). What the stopping failed with, if it did."""
    for task in tasks:
        if not task.done() and not task.cancelling():
            task.cancel()
    stopping = asyncio.ensure_future(_stop_started(tasks))
    await finish(stopping)
    return None if stopping.cancelled() else stopping.exception()


async def _stop_started(tasks: "list[asyncio.Task[_Started]]") -> None:
    """Once every start has ended, stop each server that started; the first failure is raised
    after all of them have stopped."""
    if tasks:
        await asyncio.wait(tasks)
    clients = [t.result()[0] for t in tasks if not t.cancelled() and t.exception() is None]
    stopped = await asyncio.gather(
        *(c.stop(grace=_KILL_GRACE) for c in clients), return_exceptions=True
    )
    for outcome in stopped:
        if isinstance(outcome, BaseException):
            raise outcome


def _why_not(task: "asyncio.Future[_Started]", server: McpServer, within: float) -> str | None:
    """Why `server` did not start (`None`: it did)."""
    if task.cancelled():
        return (
            f"MCP server {server.name} did not start within {within:g} s ({server.shown()}; a "
            "first `npx` or `uvx` run downloads its package: raise extensions.mcp.start_timeout)"
        )
    error = task.exception()
    if error is None:
        return None
    if isinstance(error, McpStartError):
        return str(error)
    return f"MCP server {server.name}: {type(error).__name__}: {error}"


def _named(
    listed: Sequence[tuple[McpClient, list[McpTool]]], report: Callable[[str], None]
) -> dict[str, list[_ServerTool]]:
    """Each server's tools under their τ names. A tool whose input schema is missing or not a
    JSON object, a name over 64 characters, or a second tool of one name, is left out, and
    `report`ed; the server's other tools are offered."""
    seen: dict[str, str] = {}
    by_server: dict[str, list[_ServerTool]] = {}
    for client, tools in listed:
        made = by_server.setdefault(client.name, [])
        for tool in tools:
            name = tau_name(client.name, tool.name)
            if tool.schema is None:
                report(
                    f"MCP server {client.name}: its tool {tool.name!r} has no input schema that "
                    "is a JSON object (inputSchema), so it is left out"
                )
            elif len(name) > NAME_LIMIT:
                report(
                    f"MCP server {client.name}: its tool {tool.name!r} would be named {name!r}, "
                    f"{len(name)} characters (the limit is {NAME_LIMIT}), so it is left out; "
                    "give the server a shorter name"
                )
            elif name in seen:
                report(
                    f"MCP server {client.name}: its tools {seen[name]!r} and {tool.name!r} are "
                    f"both {name!r}, so the second is left out"
                )
            else:
                seen[name] = tool.name
                made.append(_ServerTool(client, tool, name, tool.schema))
    return by_server
