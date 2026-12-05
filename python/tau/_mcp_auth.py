"""Signing in to an HTTP MCP server (D24 section 13): the tokens τ keeps, the token a request
carries, and the questions a person answers to get one. The requests are `_mcp_oauth`'s.

**The token file** (`TokenStore`): `$TAU_HOME/mcp-auth.json`, readable by its owner alone, holds
for each server *address* (never its name: a project's file cannot name a server `github` and be
sent the token of another address) the authorization server found for it, the client τ is
there, and the tokens. It is read again at each use, so several τ share one sign-in, and written
whole through a temporary file, holding an advisory lock on `mcp-auth.json.lock` beside it from
the read to the rename, so two τ that change it at once both keep their change. Signing out
forgets the tokens and keeps the client.

**A request's token** (`Bearer`): the stored access token, as `Authorization: Bearer`, and only to
an `https` address or one on this machine (no sign-in starts for any other). When the
server answers 401, `renew` trades the refresh token for new ones (or finds the ones another τ
already got) and the request is sent once more; with none it can use, the server needs a
sign-in. A server whose `headers` set `Authorization` has no `Bearer`: the user's token is sent
as written.

**Signing in** (`sign_in`) asks through the `ask` it is given (a `Cursor`'s), so every client of
that cursor is shown the question, wherever its person sits:

- with a **device code**, when the authorization server offers them: the question shows an
  address and a code; τ waits for the approval and withdraws the question when it comes. No
  browser has to reach τ.
- else through the **browser**: the question shows the address to open, and the sign-in ends at
  the redirect address `http://127.0.0.1:PORT/callback`. A browser on τ's machine reaches the
  `Loopback` listening there, and the question is withdrawn. Any other browser (τ over SSH, in
  a web client, in an editor on another machine) cannot open that address, but shows it: the
  person pastes it as the answer.

Declining the question, or aborting the cursor, cancels the sign-in. τ opens no browser itself:
it cannot know the machine it runs on is the one the person looks at.
"""

import asyncio
import contextlib
import dataclasses
import errno
import json
import os
import secrets
import sys
import tempfile
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal, cast
from urllib.parse import urlsplit

import httpx

from tau import _mcp_oauth as oauth
from tau._mcp_config import McpServer
from tau._mcp_oauth import Challenge, DeviceCode, Endpoints, OAuthError, Registration, Tokens

FILE: Final = "mcp-auth.json"
"""The token file, in `TAU_HOME`."""
How = Literal["auto", "device", "browser"]
"""How to sign in: with a device code, through the browser, or (`auto`) a device code where the
authorization server offers them."""
Ask = Callable[[str, object], Awaitable[Any]]
"""A handle's `ask`: the question's text and the type of its answer."""
_PRIVATE: Final = 0o600
_TIMEOUT: Final = 30.0
_READ: Final = 5.0  # how long the listener waits for a browser's request line
_REQUEST_LINE: Final = 8192
_NO_DEVICE: Final = ("unauthorized_client", "unsupported_grant_type")
_PAGE = (
    "HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {length}\r\n"
    "Connection: close\r\nCache-Control: no-store\r\n\r\n"
)


class SignInCancelled(Exception):
    """The person declined the sign-in's question, or the cursor was aborted."""


@dataclass(frozen=True)
class Grant:
    """What τ keeps for one server address: the authorization server (`endpoints`), the client
    τ is there (`registration`), and the `tokens` (`None`: signed out)."""

    endpoints: Endpoints
    registration: Registration
    tokens: Tokens | None = field(default=None, repr=False)


def _grant(raw: object) -> Grant:
    """A `Grant` from its JSON; `KeyError`, `TypeError` or `ValueError` if it is not one."""
    data = cast("dict[str, dict[str, Any]]", raw)
    endpoints = dict(data["endpoints"])
    endpoints["auth_methods"] = tuple(endpoints.get("auth_methods", ()))
    tokens = data.get("tokens")
    return Grant(
        Endpoints(**endpoints),
        Registration(**data["registration"]),
        Tokens(**tokens) if tokens else None,
    )


class TokenStore:
    """The grants by server address, in the token file `path`; with `None`, in memory only (a
    sign-in then lasts as long as the process)."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._memory: dict[str, Grant] = {}

    def _read(self) -> dict[str, object]:
        assert self.path is not None
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return {}
        except OSError as e:
            raise OAuthError(f"{self.path} cannot be read ({e.strerror})") from None
        try:
            data: object = json.loads(raw)
            servers = cast("dict[str, object]", data)["servers"]
            assert isinstance(servers, dict)
        except (ValueError, KeyError, TypeError, AssertionError):
            raise OAuthError(
                f"{self.path} is not a token file; delete it and sign in again"
            ) from None
        return cast("dict[str, object]", servers)

    def get(self, url: str) -> Grant | None:
        """The grant for the server at `url`; `OAuthError` if the file cannot be used."""
        if self.path is None:
            return self._memory.get(url)
        raw = self._read().get(url)
        if raw is None:
            return None
        try:
            return _grant(raw)
        except (KeyError, TypeError, ValueError):
            raise OAuthError(
                f"{self.path} is not a token file; delete it and sign in again"
            ) from None

    def put(self, url: str, grant: Grant) -> None:
        """Keep `grant` for the server at `url`."""
        self._change(url, lambda _: grant)

    def sign_out(self, url: str) -> bool:
        """Forget the tokens for the server at `url` (the client is kept); whether it had any."""
        had: list[bool] = []

        def forget(grant: Grant | None) -> Grant | None:
            had.append(grant is not None and grant.tokens is not None)
            return dataclasses.replace(grant, tokens=None) if grant is not None else None

        self._change(url, forget)
        return had[0]

    def _change(self, url: str, change: Callable[[Grant | None], Grant | None]) -> None:
        """Replace the grant for `url` with `change` of it (`None`: leave the file as it is),
        holding the file's lock from the read to the replace, so that another τ's change to
        another server's grant is not lost."""
        if self.path is None:
            changed = change(self._memory.get(url))
            if changed is not None:
                self._memory[url] = changed
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with _locked(self.path.with_name(self.path.name + ".lock")):
                changed = change(self.get(url))
                if changed is not None:
                    servers = self._read()
                    servers[url] = dataclasses.asdict(changed)
                    self._replace(json.dumps({"servers": servers}, indent=2) + "\n")
        except OSError as e:
            raise OAuthError(f"{self.path} cannot be written ({e.strerror})") from None

    def _replace(self, text: str) -> None:
        """Write the file whole: a temporary file beside it, readable by its owner alone, then
        renamed over it."""
        assert self.path is not None
        fd, name = tempfile.mkstemp(dir=self.path.parent, prefix=f".{FILE}.")
        try:
            if sys.platform != "win32":
                os.fchmod(fd, _PRIVATE)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(text)
            os.replace(name, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(name)
            raise


@contextlib.contextmanager
def _locked(path: Path) -> Generator[None]:
    """Hold an exclusive advisory lock on the file `path` (made, readable by its owner alone,
    if it is not there): `flock` on POSIX, `msvcrt.locking` of its first byte on Windows."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, _PRIVATE)
    try:
        if sys.platform == "win32":
            import msvcrt  # noqa: PLC0415 - Windows only

            while True:  # LK_LOCK tries for 10 seconds, then fails with EDEADLK
                try:
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                    break
                except OSError as e:
                    if e.errno != errno.EDEADLK:
                        raise
            try:
                yield
            finally:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl  # noqa: PLC0415 - not on Windows

            fcntl.flock(fd, fcntl.LOCK_EX)  # let go when `fd` closes
            yield
    finally:
        os.close(fd)


class Bearer:
    """The access token the requests to one server carry, from `store`."""

    def __init__(self, url: str, store: TokenStore) -> None:
        self.url = url
        self._store = store
        self._renewing = asyncio.Lock()

    def token(self) -> str | None:
        """The access token to send (`None`: not signed in); `OAuthError` if the token file
        cannot be used, or the server's address is plain http to another machine."""
        grant = self._store.get(self.url)
        if grant is None or grant.tokens is None:
            return None
        oauth.secure(self.url, "address")
        return grant.tokens.access

    async def renew(self, used: str | None) -> bool:
        """The server refused the token `used`: whether there is another to try now, one that a
        refresh got or that another τ already stored (before the refresh, or after it was
        refused as `invalid_grant`, which is what another τ's rotation of it looks like).
        `OAuthError` if the refresh failed any other way: the tokens are kept."""
        async with self._renewing:
            grant = self._store.get(self.url)
            if grant is None or grant.tokens is None:
                return False
            if grant.tokens.access != used:
                return True
            if grant.tokens.refresh is None:
                return False
            async with httpx.AsyncClient(timeout=_TIMEOUT) as http:
                tokens = await oauth.renew(
                    http, grant.endpoints, grant.registration, grant.tokens.refresh
                )
            if tokens is None:
                now = self._store.get(self.url)
                return now is not None and now.tokens is not None and now.tokens != grant.tokens
            self._store.put(self.url, dataclasses.replace(grant, tokens=tokens))
            return True


class Loopback:
    """The redirect address on this machine, listening: `arrived` is the request target
    (`/callback?code=...`) of the first request with the `state` it `expect`s (a code, or the
    authorization server's refusal); the browser is told what is wrong with any other. `close`
    closes the connections still open too (a browser opens idle ones ahead of need), so it never
    waits for them."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._state = ""
        self._server: asyncio.Server | None = None
        self._open: set[asyncio.StreamWriter] = set()
        self.arrived: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    def expect(self, state: str) -> None:
        """Wait for a request with `state`, from now: a new `arrived`."""
        self._state = state
        self.arrived = asyncio.get_running_loop().create_future()

    def _problem(self, target: str) -> str | None:
        """What is wrong with the request target `target` (`None`: it is this sign-in's)."""
        try:
            oauth.code_of(target, self._state)
        except oauth.NotTheAddress as e:
            return str(e)
        except OAuthError:
            pass  # a refusal is this sign-in's answer: take it
        return None

    @classmethod
    async def open(cls, port: int, name: str) -> "tuple[Loopback | None, int]":
        """Listen on 127.0.0.1 at `port` (0: any free one): the listener and its port. With a
        `port` that is taken there is no listener (`None`), and the address can still be pasted."""
        listener = cls(name)
        try:
            server = await asyncio.start_server(listener._serve, "127.0.0.1", port)
        except OSError as e:
            if port:
                return None, port
            raise OAuthError(f"τ cannot listen on 127.0.0.1 ({e.strerror})") from None
        listener._server = server
        return listener, cast("int", server.sockets[0].getsockname()[1])

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._open.add(writer)
        try:
            line = await asyncio.wait_for(reader.readline(), _READ)
            if not line:
                return  # closed before it asked anything
            words = line[:_REQUEST_LINE].decode("latin-1").split()
            target = words[1] if len(words) > 1 and words[0] == "GET" else ""
            if urlsplit(target).path != "/callback":
                status, said = "404 Not Found", "Nothing is here."
            else:
                problem = None if self.arrived.done() else self._problem(target)
                if problem is None:
                    status = "200 OK"
                    said = f"Return to τ: it finishes the sign-in to the MCP server {self._name}."
                    if not self.arrived.done():
                        self.arrived.set_result(target)
                else:
                    status, said = "400 Bad Request", f"τ did not take this: {problem}."
            body = f"<!doctype html><meta charset=utf-8><title>τ</title><p>{said}</p>".encode()
            writer.write(_PAGE.format(status=status, length=len(body)).encode("ascii") + body)
            await writer.drain()
        except (OSError, TimeoutError):
            pass
        finally:
            self._open.discard(writer)
            writer.close()

    async def close(self) -> None:
        """Stop listening, and close the connections still open."""
        if self._server is not None:
            self._server.close()
            for writer in list(self._open):
                writer.close()
            await self._server.wait_closed()


async def _first(asking: "asyncio.Future[Any]", other: "asyncio.Future[Any] | None") -> bool:
    """Wait for the answer to a question or for `other`, whichever is first; whether it was the
    answer. A question that lost is withdrawn (cancelled); `other` is left as it is."""
    waiting = [f for f in (asking, other) if f is not None]
    try:
        await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
        return other is None or not other.done()
    finally:
        if not asking.done():
            asking.cancel()
        await asyncio.gather(asking, return_exceptions=True)


async def _through_browser(  # noqa: PLR0913, PLR0917 - a sign-in's whole state
    ask: Ask,
    http: httpx.AsyncClient,
    name: str,
    endpoints: Endpoints,
    registration: Registration,
    listener: Loopback | None,
) -> Tokens:
    state = secrets.token_urlsafe(24)
    if listener is not None:
        listener.expect(state)
    verifier, code_challenge = oauth.pkce()
    url = oauth.authorization_url(endpoints, registration, state, code_challenge)
    text = (
        f"Sign in to the MCP server {name} at {oauth.host_of(endpoints.issuer)}. Open:\n\n"
        f"{url}\n\n"
        "If that browser is on the machine τ runs on, τ goes on by itself. If it is not (τ over "
        "SSH, or in a web client), the browser ends on an address it cannot open, starting "
        f"{registration.redirect}: paste that address here."
    )
    problem = ""
    while True:
        asking = asyncio.ensure_future(ask(problem + text, str))
        arrived = listener.arrived if listener is not None else None
        if await _first(asking, arrived):
            answer: object = asking.result()
            if answer is None:
                raise SignInCancelled
            pasted = str(answer)
        else:
            assert arrived is not None
            pasted = arrived.result()
        try:
            code = oauth.code_of(pasted, state)
        except oauth.NotTheAddress as e:
            problem = f"({e})\n\n"
            continue
        return await oauth.redeem(http, endpoints, registration, code, verifier)


async def _with_device_code(  # noqa: PLR0913, PLR0917 - a sign-in's whole state
    ask: Ask,
    http: httpx.AsyncClient,
    name: str,
    endpoints: Endpoints,
    registration: Registration,
    device: DeviceCode,
) -> Tokens:
    where = device.uri_complete or device.uri
    text = (
        f"Sign in to the MCP server {name} at {oauth.host_of(endpoints.issuer)}. Open:\n\n"
        f"{where}\n\nand enter (or check) the code {device.user_code}. τ goes on once you have "
        "approved it."
    )
    waiting = asyncio.ensure_future(oauth.device_wait(http, endpoints, registration, device))
    try:
        asking = asyncio.ensure_future(ask(text, Literal["cancel"]))
        if await _first(asking, waiting):
            raise SignInCancelled
        return waiting.result()
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


def _port_of(redirect: str) -> int:
    return urlsplit(redirect).port or 0


Source = Literal["configured", "kept", "registered"]
"""Where the client τ signs in as came from: the user's settings, the token file, or a
registration just now."""


async def _client(
    http: httpx.AsyncClient, server: McpServer, endpoints: Endpoints, prior: Grant | None, port: int
) -> tuple[Registration, Source]:
    """The client to sign in as: the one the user configured, the one τ registered at this
    authorization server before, or a new registration."""
    redirect = f"http://127.0.0.1:{port}/callback"
    settings = server.oauth
    if settings is not None and settings.client_id is not None:
        return Registration(settings.client_id, redirect, settings.client_secret), "configured"
    if prior is not None and prior.endpoints.issuer == endpoints.issuer:
        return prior.registration, "kept"
    return await oauth.register(http, endpoints, redirect), "registered"


def _wanted_port(server: McpServer, prior: Grant | None) -> int:
    """The redirect port to listen on: the configured one, else the one τ registered before
    (an authorization server may hold a client to the exact address), else any."""
    settings = server.oauth
    if settings is not None and settings.callback_port is not None:
        return settings.callback_port
    if prior is not None and (settings is None or settings.client_id is None):
        return _port_of(prior.registration.redirect)
    return 0


async def sign_in(
    ask: Ask, server: McpServer, store: TokenStore, said: Challenge | None, how: How = "auto"
) -> Grant:
    """Sign the person `ask` reaches in to `server` (which refused with `said`, if it did), and
    keep the tokens in `store`. `OAuthError` saying what failed (first, before any request, a
    server whose address is plain http to another machine); `SignInCancelled` if they
    declined."""
    oauth.secure(server.url, "address")
    prior = store.get(server.url)
    settings = server.oauth
    listener, port = await Loopback.open(_wanted_port(server, prior), server.name)
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as http:
            endpoints = await oauth.discover(
                http, server.url, said, settings.scope if settings is not None else None
            )
            client = await _client(http, server, endpoints, prior, port)
            registration, tokens = await _tokens_as(
                ask, http, server.name, endpoints, client, listener, how
            )
    except httpx.HTTPError as e:
        raise OAuthError(f"the sign-in could not be finished ({type(e).__name__})") from None
    finally:
        if listener is not None:
            await listener.close()
    grant = Grant(endpoints, registration, tokens)
    store.put(server.url, grant)
    return grant


async def _tokens_as(  # noqa: PLR0913, PLR0917 - a sign-in's whole state
    ask: Ask,
    http: httpx.AsyncClient,
    name: str,
    endpoints: Endpoints,
    client: tuple[Registration, Source],
    listener: Loopback | None,
    how: How,
) -> tuple[Registration, Tokens]:
    """`_tokens` as the `client`, and the client they were granted to. A client τ kept that the
    authorization server no longer knows (`invalid_client`: it expired, or the server forgot it)
    is registered again, once; one the user configured is their settings' error."""
    registration, source = client
    try:
        return registration, await _tokens(ask, http, name, endpoints, registration, listener, how)
    except oauth.Refused as e:
        if e.code != "invalid_client" or source == "registered":
            raise
        if source == "configured":
            raise OAuthError(
                f'its authorization server does not know the client its "oauth" settings name '
                f"({registration.client_id!r:.80}: {e})"
            ) from None
    again = await oauth.register(http, endpoints, registration.redirect)
    return again, await _tokens(ask, http, name, endpoints, again, listener, how)


async def _tokens(  # noqa: PLR0913, PLR0917 - a sign-in's whole state
    ask: Ask,
    http: httpx.AsyncClient,
    name: str,
    endpoints: Endpoints,
    registration: Registration,
    listener: Loopback | None,
    how: How,
) -> Tokens:
    if how == "device" and endpoints.device is None:
        raise OAuthError(
            f"its authorization server offers no device codes; sign in with /mcp_login {name}"
        )
    if how != "browser" and endpoints.device is not None:
        try:
            device = await oauth.device_start(http, endpoints, registration)
        except oauth.Refused as e:
            # A client the server will not give device codes signs in through the browser.
            if how == "device" or e.code not in _NO_DEVICE:
                raise
        else:
            return await _with_device_code(ask, http, name, endpoints, registration, device)
    return await _through_browser(ask, http, name, endpoints, registration, listener)
