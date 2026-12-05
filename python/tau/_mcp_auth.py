"""Signing in to an HTTP MCP server (D24 section 13): the tokens τ keeps, the token a request
carries, and the questions a person answers to get one. The requests are `_mcp_oauth`'s.

**The token file** (`TokenStore`): `$TAU_HOME/mcp-auth.json`, readable by its owner alone, holds
for each server *address* (never its name: a project's file cannot name a server `github` and be
sent the token of another address) the authorization server found for it, the client τ is
there, and the tokens. It is written whole through a temporary file, holding an advisory lock on
`mcp-auth.json.lock` beside it from the read to the rename, so two τ that change it at once both
keep their change. Signing out forgets the tokens and keeps the client.

**A server's standing** (`Authorization`, one for each HTTP server): the grant it holds in memory,
the token its requests carry, and, once it refuses, what a sign-in must answer. The file is read
at the start, when a token is refused (several τ share one sign-in: another may have renewed
it already), and when signing in or out; never per request. When the server answers 401,
`refused` trades the refresh token for new ones (or finds the ones another τ already got) and the
request is sent once more; with none it can use, the server needs a sign-in. A server whose
`headers` set `Authorization` is `fixed`: the user's token is sent as written. The token goes
only to an `https` address or one on this machine (no sign-in starts for any other).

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
_NOT_THIS_CLIENT: Final = ("invalid_client", "unauthorized_client")
_UNAUTHORIZED: Final = 401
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

    def sign_out(self, url: str) -> tuple[bool, Grant | None]:
        """Forget the tokens for the server at `url` (the client is kept): whether it had any,
        and the grant now stored (`None`: there is none)."""
        was: list[tuple[bool, Grant | None]] = []

        def forget(grant: Grant | None) -> Grant | None:
            now = dataclasses.replace(grant, tokens=None) if grant is not None else None
            was.append((grant is not None and grant.tokens is not None, now))
            return now

        self._change(url, forget)
        return was[0]

    def renewed(self, url: str, started: Tokens, tokens: Tokens) -> Grant | None:
        """Keep `tokens`, a refresh of `started`, for the server at `url`, only if the grant stored
        is still the one the refresh started from (another τ, or a sign-in or sign-out, may have
        changed it while the refresh was out): the grant stored then, `None` if there is none."""
        stored: list[Grant | None] = []

        def keep(grant: Grant | None) -> Grant | None:
            if grant is not None and grant.tokens == started:
                grant = dataclasses.replace(grant, tokens=tokens)
                stored.append(grant)
                return grant
            stored.append(grant)
            return None

        self._change(url, keep)
        return stored[0]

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


class Authorization:
    """What one HTTP server's requests carry, and what signing in to it needs: the server's
    standing as τ knows it.

    - **Fixed** (`fixed`): its `headers` set `Authorization`. The user's token is sent as
      written, a refusal of it is the user's to mend, and no sign-in applies.
    - **Unsigned**: no grant for this address. Requests carry no token. A 401 makes it Needed.
    - **Granted**: the grant is held in memory, and its access token is sent (`token`: never a
      read of the token file). A 401 makes it **Renewing** (`refused`); a 403 for want of scope
      makes it Needed, with no refresh, since a refresh cannot widen scope.
    - **Renewing** (a request holds the lock): the token file is read again, and another τ's
      different access token is taken. Otherwise the refresh token is traded: its tokens are
      written, `invalid_grant` reads the file once more (another τ's rotation looks the same) and
      else makes it Needed, and any other failure is the call's error, naming it, with the tokens
      kept.
    - **Needed** (`challenge`, `scope`): waits for `/mcp_login`, which `sign_in` answers with the
      `challenge` that was refused and the `scope` a step-up asked for. Nothing signs in by
      itself. `sign_out` keeps the client and forgets the tokens: Unsigned again.

    The token file is read at `load` (the start), when a token is refused, and when signing in or
    out; never per request, and never for a server with no grant. A file that cannot be read at
    the start is no matter to a server that never needs a token: it is read again, and the error
    raised, where a sign-in or a renewal needs it. Another τ's sign-out is seen here only when
    our token is refused."""

    def __init__(self, server: McpServer, store: TokenStore) -> None:
        self.name = server.name
        self.url = server.url
        self.store = store
        self.fixed = any(h.lower() == "authorization" for h in server.headers)
        self.challenge: Challenge | None = None
        """What the server's last refusal said, once it is Needed."""
        self.scope: str | None = None
        """The scope a step-up needs beyond what the challenge names."""
        self._grant: Grant | None = None
        self._lapsed = False  # the tokens in `_grant` are refused: none is sent
        self._unreadable: OAuthError | None = None  # why the token file could not be used at start
        self._renewing = asyncio.Lock()

    def load(self) -> None:
        """Take the grant the token file holds for this address, at the start."""
        if self.fixed:
            return
        try:
            self._grant = self.store.get(self.url)
        except OAuthError as e:
            self._unreadable = e  # no matter to a server that needs no token; read again, and
            # raised, where a sign-in or a renewal needs the file

    @property
    def needed(self) -> bool:
        """Whether it waits for a sign-in."""
        return self.challenge is not None

    @property
    def unreadable(self) -> str | None:
        """Why the token file could not be used at the start, if it could not: what a server that
        then refuses for want of a token says, since a sign-in it had may be in that file."""
        return None if self._unreadable is None else str(self._unreadable)

    @property
    def lapsed(self) -> bool:
        """Whether a sign-in it had was refused and could not be renewed."""
        return self._lapsed

    def token(self) -> str | None:
        """The access token to send (`None`: none to send); `OAuthError` if the server's address
        is plain http to another machine."""
        grant = self._grant
        if self.fixed or self._lapsed or grant is None or grant.tokens is None:
            return None
        oauth.secure(self.url, "address")
        return grant.tokens.access

    async def refused(self, used: str | None, said: Challenge, *, renewed: bool = False) -> bool:
        """The server refused a request that carried the token `used` (`None`: none), saying
        `said`: whether there is another token to try now (never, if `renewed`: the token was
        from a renewal, and is refused too). `OAuthError` if the token file cannot be used, or
        the refresh failed any other way (the tokens are kept)."""
        if self.fixed:
            return False
        if said.status != _UNAUTHORIZED:  # for want of scope: only a new sign-in widens it
            held = self._grant
            granted = None
            if held is not None and held.tokens is not None:
                # a token response may leave `scope` out (RFC 6749 section 5.1): it is then what
                # was asked for
                granted = held.tokens.scope or held.endpoints.scope
            self._need(said, oauth.union_scopes(granted, said.scope))
            return False
        if used is None:
            self._need(said)
            return False
        if renewed:
            self._lapse(said)
            return False
        return await self._renew(used, said)

    def _need(self, said: Challenge, scope: str | None = None) -> None:
        self.challenge = said
        if scope is not None:
            self.scope = scope

    def _lapse(self, said: Challenge) -> None:
        self._lapsed = True
        self._need(said)

    async def _renew(self, used: str, said: Challenge) -> bool:
        async with self._renewing:
            held = self._grant
            if held is not None and held.tokens is not None and held.tokens.access != used:
                # renewed while this request waited, unless that renewal's token was refused too
                return not self._lapsed
            if await self._another(used):
                if self._lapsed:  # tokens that work came from the file or a refresh
                    self._lapsed = False
                    self.challenge = None
                return True
            self._lapse(said)
            return False

    async def _another(self, used: str) -> bool:
        """Whether there is an access token other than `used` to take: another τ's in the token
        file, or one the refresh gets."""
        grant = self._grant = self.store.get(self.url)
        if grant is None or grant.tokens is None:  # signed out by another τ
            return False
        if grant.tokens.access != used:
            return True
        if grant.tokens.refresh is None:
            return False
        return await self._refreshed(grant, grant.tokens.refresh)

    async def _refreshed(self, grant: Grant, refresh: str) -> bool:
        """Trade `refresh` for new tokens and keep them, unless what is stored changed while the
        refresh was out (then that is taken); whether there are tokens to try."""
        assert grant.tokens is not None
        async with httpx.AsyncClient(timeout=_TIMEOUT) as http:
            tokens = await oauth.renew(http, grant.endpoints, grant.registration, refresh)
        if tokens is None:  # invalid_grant: another τ's rotation looks the same
            again = self.store.get(self.url)
            if again is None or again.tokens is None or again.tokens == grant.tokens:
                return False
            self._grant = again
            return True
        self._grant = stored = self.store.renewed(self.url, grant.tokens, tokens)
        return stored is not None and stored.tokens is not None

    async def signed_in(self, grant: Grant) -> None:
        """A sign-in ended with `grant`: keep it, after any renewal under way."""
        async with self._renewing:
            self.store.put(self.url, grant)
            self._grant = grant
            self.challenge = self.scope = self._unreadable = None
            self._lapsed = False

    async def sign_out(self) -> bool:
        """Forget the tokens (the client is kept), after any renewal under way: whether there
        were any. `OAuthError` if the token file cannot be used."""
        async with self._renewing:
            had, self._grant = self.store.sign_out(self.url)
            self.challenge = self.scope = self._unreadable = None
            self._lapsed = False
            return had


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


class _Forgotten(Exception):
    """A client τ kept is not one the authorization server takes: sign in again without it."""


async def _client(
    http: httpx.AsyncClient, server: McpServer, endpoints: Endpoints, prior: Grant | None
) -> tuple[Registration, Source, Loopback | None]:
    """The client to sign in as, with its redirect address, and the listener open on that
    address's port (`None`: the port is taken, and the address can still be pasted): the one the
    user configured (its redirect at `callbackPort`, else any free port), the one τ registered at
    this authorization server before (if its redirect is at the `callbackPort`, when there is one:
    an authorization server holds a client to the exact address), or a new registration."""
    settings = server.oauth
    wanted = settings.callback_port if settings is not None else None
    if settings is not None and settings.client_id is not None:
        method = oauth.configured_method(endpoints, settings.client_secret)
        listener, port = await Loopback.open(wanted or 0, server.name)
        redirect = f"http://127.0.0.1:{port}/callback"
        found = Registration(settings.client_id, redirect, settings.client_secret, method)
        return found, "configured", listener
    if (
        prior is not None
        and prior.endpoints.issuer == endpoints.issuer
        and wanted in (None, _port_of(prior.registration.redirect))
    ):
        listener, _ = await Loopback.open(_port_of(prior.registration.redirect), server.name)
        return prior.registration, "kept", listener
    listener, port = await Loopback.open(wanted or 0, server.name)
    try:
        registration = await oauth.register(http, endpoints, f"http://127.0.0.1:{port}/callback")
    except BaseException:
        if listener is not None:
            await listener.close()
        raise
    return registration, "registered", listener


async def sign_in(
    ask: Ask, server: McpServer, authorization: Authorization, how: How = "auto"
) -> Grant:
    """Sign the person `ask` reaches in to `server`, which `authorization` says refused (its
    `challenge` and the `scope` a step-up needs), and keep the tokens. The steps: discover the
    authorization server; the scope (the user's setting with what a step-up needs, else the
    challenge's, else the metadata's); the client and its redirect; the flow (device code or
    browser). A client τ kept that the authorization server does not take (`invalid_client` or
    `unauthorized_client`) is dropped and the steps run once more. `OAuthError` saying what
    failed (first, before any request, a server whose address is plain http to another machine,
    and a token file that cannot be used); `SignInCancelled` if they declined."""
    oauth.secure(server.url, "address")
    prior = authorization.store.get(server.url)
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as http:
            try:
                grant = await _steps(ask, http, server, authorization, prior, how)
            except _Forgotten:
                grant = await _steps(ask, http, server, authorization, None, how)
    except httpx.HTTPError as e:
        raise OAuthError(f"the sign-in could not be finished ({type(e).__name__})") from None
    await authorization.signed_in(grant)
    return grant


async def _steps(  # noqa: PLR0913, PLR0917 - a sign-in's whole state
    ask: Ask,
    http: httpx.AsyncClient,
    server: McpServer,
    authorization: Authorization,
    prior: Grant | None,
    how: How,
) -> Grant:
    """One run of the sign-in's steps, as the client `prior` was if it can still be."""
    settings = server.oauth
    scope = oauth.union_scopes(
        settings.scope if settings is not None else None, authorization.scope
    )
    endpoints = await oauth.discover(http, server.url, authorization.challenge, scope)
    registration, source, listener = await _client(http, server, endpoints, prior)
    try:
        tokens = await _tokens(
            ask, http, server.name, endpoints, registration, source, listener, how
        )
    except oauth.Refused as e:
        if e.code in _NOT_THIS_CLIENT and source == "kept":
            raise _Forgotten from None
        if e.code == "invalid_client" and source == "configured":
            raise OAuthError(
                f'its authorization server does not know the client its "oauth" settings name '
                f"({registration.client_id!r:.80}: {e})"
            ) from None
        raise
    finally:
        if listener is not None:
            await listener.close()
    return Grant(endpoints, registration, tokens)


async def _tokens(  # noqa: PLR0913, PLR0917 - a sign-in's whole state
    ask: Ask,
    http: httpx.AsyncClient,
    name: str,
    endpoints: Endpoints,
    registration: Registration,
    source: Source,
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
            # A client the server will not give device codes signs in through the browser; so
            # does a configured one it does not know there, and the token endpoint's verdict on
            # it is the one that counts.
            browser = e.code in _NO_DEVICE or (
                e.code == "invalid_client" and source == "configured"
            )
            if how == "device" or not browser:
                raise
        else:
            return await _with_device_code(ask, http, name, endpoints, registration, device)
    return await _through_browser(ask, http, name, endpoints, registration, listener)
