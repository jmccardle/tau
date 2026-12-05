"""OAuth for an HTTP MCP server (D24 section 13): what the MCP authorization specification
(2025-11-25) asks of a client, as requests. Nobody is asked anything here (`_mcp_auth` does that)
and nothing is kept.

**What a refusal says.** `challenge` reads the `WWW-Authenticate` of a 401 or 403: where the
server's metadata is, the scope it wants, and its error.

**Discovery** (`discover`). The server's *protected resource metadata* (RFC 9728), from the
address its challenge names, or else `/.well-known/oauth-protected-resource` with and without the
server's path, names its authorization server; a server that publishes none is its own
(the 2025-03-26 specification). The authorization server's metadata (RFC 8414, or OpenID
Connect discovery) names its endpoints. Refused: metadata whose `resource` is not the server's
address or an address above it, metadata whose `issuer` is not the one asked for, and any
endpoint that is not `https` (plain `http` only on this machine). The MCP server's own address
is held to the same (`secure`): a token is never sent to it in the clear.

**The client.** `register` is dynamic client registration (RFC 7591), as a public client (no
secret) with one redirect address on this machine. A client the user registered themselves comes
from the server's `oauth` settings instead.

**Tokens.** Two grants: the authorization code with PKCE (`pkce`, `authorization_url`,
`code_of`, `redeem`), which needs S256 in the metadata, and the device code (RFC 8628:
`device_start`, `device_wait`), offered when the metadata has a `device_authorization_endpoint`.
Every request names the server as its `resource` (RFC 8707). `renew` trades a refresh token.

An `OAuthError`'s message completes `MCP server NAME: ...`. No token, code or secret is ever in
one: what a server answers is quoted only from its `error` and `error_description`.
"""

import asyncio
import base64
import hashlib
import re
import secrets
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, cast
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

DEVICE_GRANT: Final = "urn:ietf:params:oauth:grant-type:device_code"
CLIENT_NAME: Final = "τ (tau)"
_OK: Final = 200
_CLIENT_ERRORS: Final = 400
_NOT_FOUND: Final = 404
_SLOW_DOWN: Final = 5.0  # RFC 8628 section 3.5: what `slow_down` adds to the interval
_LOCAL: Final = ("127.0.0.1", "::1", "localhost")
_PARAM = re.compile(r'([A-Za-z_]+)\s*=\s*(?:"([^"]*)"|([^\s,]+))')


class OAuthError(Exception):
    """A step of a sign-in failed; the message completes `MCP server NAME: ...`."""


class NotTheAddress(ValueError):
    """What was pasted is not the address this sign-in's browser ended on; the message says how
    it differs. The person can paste again."""


class Refused(OAuthError):
    """The authorization server answered an OAuth error (at its token or device endpoint, or in
    the address it sent the browser back to); `code` is its `error`."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Challenge:
    """What a server's 401 or 403 said (`WWW-Authenticate: Bearer ...`): the `status`, where its
    protected resource metadata is, the `scope` it wants, and its `error` and `description`."""

    status: int
    resource_metadata: str | None = None
    scope: str | None = None
    error: str | None = None
    description: str | None = None


def challenge(status: int, www_authenticate: str | None) -> Challenge:
    """The `Challenge` of a response with `status` and that `WWW-Authenticate` (`None`: it sent
    none)."""
    found = {
        m.group(1).lower(): m.group(2) if m.group(2) is not None else m.group(3)
        for m in _PARAM.finditer(www_authenticate or "")
    }
    return Challenge(
        status,
        found.get("resource_metadata"),
        found.get("scope"),
        found.get("error"),
        found.get("error_description"),
    )


@dataclass(frozen=True)
class Endpoints:
    """An MCP server's authorization server, as discovered: its `issuer`, its `token` endpoint,
    its `authorization`, `registration` and `device` endpoints where it has them, the `resource`
    to name in each request, the `scope` to ask for (`None`: none), whether it takes PKCE with
    S256 (`s256`), and how its token endpoint lets a client say who it is (`auth_methods`)."""

    issuer: str
    token: str
    resource: str
    authorization: str | None = None
    registration: str | None = None
    device: str | None = None
    scope: str | None = None
    s256: bool = False
    auth_methods: tuple[str, ...] = ()


AUTH_METHODS: Final = ("client_secret_basic", "client_secret_post", "none")
"""How a client says who it is at the token and device endpoints, which τ can do: with its secret
in an `Authorization: Basic` header, with its secret in the form, or by its id alone."""


@dataclass(frozen=True)
class Registration:
    """The OAuth client τ is at one authorization server: its `client_id`, its `client_secret`
    if it has one (a registered public client has none), the `redirect` address it registered,
    and its `auth_method` (one of `AUTH_METHODS`) for the token and device endpoints."""

    client_id: str
    redirect: str
    client_secret: str | None = field(default=None, repr=False)
    auth_method: str = "none"


@dataclass(frozen=True)
class Tokens:
    """What a token endpoint granted: the `access` token, the `refresh` token if it gave one,
    and the `scope` it says they carry. Never shown."""

    access: str = field(repr=False)
    refresh: str | None = field(default=None, repr=False)
    scope: str | None = None


@dataclass(frozen=True)
class DeviceCode:
    """A device authorization (RFC 8628): the `user_code` a person types at `uri` (or nothing, at
    `uri_complete`), how often to ask for the token (`interval`, seconds) and for how long
    (`expires_in`)."""

    device_code: str = field(repr=False)
    user_code: str
    uri: str
    uri_complete: str | None
    interval: float
    expires_in: float


def secure(url: object, what: str) -> str:
    """`url` if it may carry a token or a sign-in: `https`, or `http` on this machine.
    `OAuthError` naming `what` otherwise."""
    parts = urlsplit(url) if isinstance(url, str) else None
    if parts is None or not parts.hostname or parts.scheme not in ("http", "https"):
        raise OAuthError(f"its {what} is not an http(s) address ({url!r:.120})")
    if parts.scheme == "http" and parts.hostname not in _LOCAL:
        raise OAuthError(
            f"its {what} is not https ({url:.120}); τ sends a sign-in or a token over plain "
            "http only on this machine, since on a network anyone on the way can read it"
        )
    return cast("str", url)


def union_scopes(*scopes: str | None) -> str | None:
    """The scopes in each of `scopes` (space-separated lists), each once, in order; `None` if
    there are none."""
    found = dict.fromkeys(word for scope in scopes for word in (scope or "").split())
    return " ".join(found) or None


def host_of(url: str) -> str:
    """The host (and port) of `url`, for a person."""
    return urlsplit(url).netloc


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _covers(resource: str, url: str) -> bool:
    """Whether the metadata's `resource` is `url` or an address above it on the same origin."""
    ours, theirs = urlsplit(url), urlsplit(resource)
    if (ours.scheme, ours.netloc.lower()) != (theirs.scheme, theirs.netloc.lower()):
        return False
    above = theirs.path.rstrip("/")
    return ours.path.rstrip("/") == above or ours.path.startswith(above + "/")


async def _document(http: httpx.AsyncClient, url: str) -> dict[str, Any] | None:
    """The JSON object at `url`: `None` if there is none there (the server answers 404, and only
    that). `OAuthError` naming the address if it could not be asked or answered anything else (an
    error status, a redirect, something that is not a JSON object)."""
    try:
        response = await http.get(url, headers={"Accept": "application/json"})
    except httpx.HTTPError as e:
        raise OAuthError(f"{url} could not be reached ({type(e).__name__})") from None
    if response.status_code == _NOT_FOUND:
        return None
    if response.status_code != _OK:
        raise OAuthError(f"{url} answered HTTP {response.status_code}, not its metadata")
    try:
        data: object = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise OAuthError(f"{url} answered something that is not a JSON object")
    return cast("dict[str, Any]", data)


async def _resource(
    http: httpx.AsyncClient, url: str, said: Challenge | None
) -> tuple[str, str, str | None]:
    """The `resource` to name, the server's issuer and the scopes its metadata lists. The address
    the challenge names is tried alone, and any failure there is an error; with none, the
    well-known addresses are tried, and a server that answers 404 at every one is its own
    authorization server (the 2025-03-26 specification)."""
    parts = urlsplit(url)
    origin, path = _origin(url), parts.path.rstrip("/")
    header = said.resource_metadata if said is not None else None
    if header:
        places = [secure(header, "resource metadata address")]
    else:
        well_known = f"{origin}/.well-known/oauth-protected-resource"
        places = list(dict.fromkeys([well_known + path, well_known]))
    for place in places:
        found = await _document(http, place)
        if found is None:
            if header:
                raise OAuthError(f"its resource metadata address {place} answered HTTP 404")
            continue
        resource, issuers = found.get("resource"), found.get("authorization_servers")
        if not isinstance(resource, str) or not _covers(resource, url):
            raise OAuthError(
                f"its resource metadata ({place}) is for {resource!r:.120}, not for {url}"
            )
        if not isinstance(issuers, list) or not issuers:
            raise OAuthError(f"its resource metadata ({place}) names no authorization server")
        scopes: object = found.get("scopes_supported")
        listed = " ".join(str(s) for s in cast("list[object]", scopes)) if scopes else None
        first = cast("list[object]", issuers)[0]
        return resource, secure(first, "authorization server"), listed if scopes else None
    return url, origin, None  # every address said 404: the server is its own authorization server


async def _issuer_metadata(http: httpx.AsyncClient, issuer: str) -> dict[str, Any]:
    origin, path = _origin(issuer), urlsplit(issuer).path.rstrip("/")
    if path:
        places = [
            f"{origin}/.well-known/oauth-authorization-server{path}",
            f"{origin}/.well-known/openid-configuration{path}",
            f"{origin}{path}/.well-known/openid-configuration",
        ]
    else:
        places = [
            f"{origin}/.well-known/oauth-authorization-server",
            f"{origin}/.well-known/openid-configuration",
        ]
    for place in places:
        found = await _document(http, place)
        if found is None:
            continue
        if str(found.get("issuer", "")).rstrip("/") != issuer.rstrip("/"):
            raise OAuthError(
                f"the authorization server metadata at {place} is for another issuer "
                f"({found.get('issuer')!r:.120}, not {issuer})"
            )
        return found
    raise OAuthError(
        f"it offers no OAuth sign-in τ can find ({host_of(issuer)} publishes no authorization "
        "server metadata); give it a token in `headers` instead"
    )


def _optional(meta: Mapping[str, Any], key: str) -> str | None:
    return secure(meta[key], key) if meta.get(key) else None


async def discover(
    http: httpx.AsyncClient, url: str, said: Challenge | None, scope: str | None = None
) -> Endpoints:
    """The authorization server of the MCP server at `url`, which refused with `said` (`None`:
    nothing was refused yet). The scope to ask for is `scope` if given (the user's setting and
    what a step-up needs), else what the challenge names, else what the server's metadata
    lists. `OAuthError` saying what is missing or was refused."""
    resource, issuer, listed = await _resource(http, url, said)
    meta = await _issuer_metadata(http, issuer)
    methods: object = meta.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    challenges: object = meta.get("code_challenge_methods_supported") or []
    return Endpoints(
        issuer=issuer,
        token=secure(meta.get("token_endpoint"), "token_endpoint"),
        resource=resource,
        authorization=_optional(meta, "authorization_endpoint"),
        registration=_optional(meta, "registration_endpoint"),
        device=_optional(meta, "device_authorization_endpoint"),
        scope=scope or (said.scope if said is not None else None) or listed,
        s256="S256" in cast("Sequence[object]", challenges),
        auth_methods=tuple(str(m) for m in cast("Sequence[object]", methods)),
    )


def _error(response: httpx.Response) -> tuple[str, str]:
    """An error answer's `error` and a sentence for it."""
    try:
        data: object = response.json()
    except ValueError:
        data = None
    body = cast("dict[str, object]", data) if isinstance(data, dict) else {}
    code = str(body.get("error") or f"HTTP {response.status_code}")[:80]
    detail = body.get("error_description")
    return code, f"{code}: {str(detail)[:200]}" if detail else code


async def _post(
    http: httpx.AsyncClient, url: str, **sent: Any
) -> httpx.Response:  # `sent`: httpx's `json`, `data`, `auth`
    try:
        return await http.post(url, headers={"Accept": "application/json"}, **sent)
    except httpx.HTTPError as e:
        raise OAuthError(f"{host_of(url)} could not be reached ({type(e).__name__})") from None


async def register(http: httpx.AsyncClient, endpoints: Endpoints, redirect: str) -> Registration:
    """Register τ with the authorization server as a public client whose redirect address is
    `redirect`. `OAuthError` if it takes no registrations or refuses this one."""
    if endpoints.registration is None:
        raise OAuthError(
            f"its authorization server ({host_of(endpoints.issuer)}) does not register clients "
            'by itself: register τ there, and write the client\'s id as "oauth": {"clientId": '
            f'"..."}} in the server\'s settings (its redirect address is {redirect}; fix the '
            'port with "callbackPort")'
        )
    grants = ["authorization_code", "refresh_token"]
    wanted: dict[str, object] = {
        "client_name": CLIENT_NAME,
        "redirect_uris": [redirect],
        "grant_types": [*grants, DEVICE_GRANT] if endpoints.device else grants,
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "application_type": "native",
    }
    if endpoints.scope:
        wanted["scope"] = endpoints.scope
    response = await _post(http, endpoints.registration, json=wanted)
    if response.status_code >= _CLIENT_ERRORS:
        raise OAuthError(f"its authorization server refused to register τ ({_error(response)[1]})")
    try:
        data: object = response.json()
    except ValueError:
        data = None
    client = cast("dict[str, object]", data).get("client_id") if isinstance(data, dict) else None
    if not isinstance(client, str) or not client:
        raise OAuthError("its authorization server registered τ without a client_id")
    given = cast("dict[str, object]", data)
    secret = given.get("client_secret")
    secret = secret if isinstance(secret, str) and secret else None
    method = given.get("token_endpoint_auth_method", "none")  # what τ asked, if it says nothing
    if method not in AUTH_METHODS or (method != "none" and secret is None):
        raise OAuthError(
            f"its authorization server registered τ for client authentication {method!r:.60}"
            + (", which τ cannot do" if method not in AUTH_METHODS else " but gave no secret")
        )
    return Registration(client, redirect, secret, cast("str", method))


def configured_method(endpoints: Endpoints, secret: str | None) -> str:
    """How a client the user registered (with `secret`, or none) says who it is: with a secret,
    the first of `client_secret_basic` and `client_secret_post` the token endpoint lists; without,
    by its id alone. `OAuthError` if it lists neither."""
    if secret is None:
        return "none"
    for method in ("client_secret_basic", "client_secret_post"):
        if method in endpoints.auth_methods:
            return method
    raise OAuthError(
        "its authorization server takes neither client_secret_basic nor client_secret_post "
        f"at its token endpoint (it lists {', '.join(endpoints.auth_methods) or 'nothing'}), "
        "the ways τ can use a client secret"
    )


def pkce() -> tuple[str, str]:
    """A PKCE code verifier and its S256 challenge (RFC 7636)."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorization_url(
    endpoints: Endpoints, registration: Registration, state: str, code_challenge: str
) -> str:
    """The address a person opens to sign in. `OAuthError` if the server has no authorization
    endpoint, or does not say it takes PKCE with S256 (the specification has a client refuse)."""
    if endpoints.authorization is None:
        raise OAuthError("its authorization server has no authorization endpoint")
    if not endpoints.s256:
        raise OAuthError(
            "its authorization server does not say it supports PKCE with S256 "
            "(code_challenge_methods_supported), so τ will not sign in through a browser there"
        )
    query = {
        "response_type": "code",
        "client_id": registration.client_id,
        "redirect_uri": registration.redirect,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "resource": endpoints.resource,
    }
    if endpoints.scope:
        query["scope"] = endpoints.scope
    joiner = "&" if "?" in endpoints.authorization else "?"
    return f"{endpoints.authorization}{joiner}{urlencode(query)}"


def code_of(pasted: str, state: str) -> str:
    """The authorization code in the address a browser was sent back to (the whole address, or
    what follows its `?`). `NotTheAddress` if it is not this sign-in's (no `code`, or another
    `state`); `Refused` if it says the sign-in was refused."""
    text = pasted.strip()
    found = parse_qs(urlsplit(text).query if "?" in text else text)
    given = found.get("state", [""])[0]
    if "error" in found and secrets.compare_digest(given.encode(), state.encode()):
        detail = found.get("error_description", [""])[0]
        why = f"{found['error'][0]}: {detail}" if detail else found["error"][0]
        raise Refused(found["error"][0][:80], f"the sign-in was refused ({why:.200})")
    code = found.get("code", [""])[0]
    if not code or not given:
        raise NotTheAddress("that is not the address the browser ended on: it holds no code")
    if not secrets.compare_digest(given.encode(), state.encode()):
        raise NotTheAddress("that address is from another sign-in (its state differs)")
    return code


def _as_client(
    form: Mapping[str, str], registration: Registration
) -> tuple[dict[str, str], httpx.BasicAuth | None]:
    """`form` with the client's authentication (RFC 6749 section 2.3, RFC 8628 section 3.1: the
    token and the device endpoint ask the same): the form to send, and the `Authorization: Basic`
    to send it with, if the client's `auth_method` is `client_secret_basic`."""
    data = dict(form)
    secret = registration.client_secret
    if registration.auth_method == "client_secret_basic":
        if secret is None:
            raise OAuthError("its client is to use client_secret_basic but has no secret")
        return data, httpx.BasicAuth(registration.client_id, secret)
    data["client_id"] = registration.client_id
    if registration.auth_method == "client_secret_post":
        if secret is None:
            raise OAuthError("its client is to use client_secret_post but has no secret")
        data["client_secret"] = secret
    return data, None


async def _grant(
    http: httpx.AsyncClient,
    endpoints: Endpoints,
    registration: Registration,
    form: Mapping[str, str],
) -> Tokens:
    """One request to the token endpoint. `Refused` for an OAuth error answer."""
    data, auth = _as_client({**form, "resource": endpoints.resource}, registration)
    response = await _post(http, endpoints.token, data=data, auth=auth)
    if response.status_code >= _CLIENT_ERRORS:
        code, said = _error(response)
        raise Refused(code, f"its authorization server refused ({said})")
    try:
        body: object = response.json()
    except ValueError:
        body = None
    granted = cast("dict[str, object]", body) if isinstance(body, dict) else {}
    access = granted.get("access_token")
    if not isinstance(access, str) or not access:
        raise OAuthError("its authorization server answered without an access token")
    kind = str(granted.get("token_type", "bearer"))
    if kind.lower() != "bearer":
        raise OAuthError(f"its authorization server granted a {kind!r:.40} token, not a bearer")
    refresh, scope = granted.get("refresh_token"), granted.get("scope")
    return Tokens(
        access,
        refresh if isinstance(refresh, str) and refresh else None,
        scope if isinstance(scope, str) else None,
    )


async def redeem(
    http: httpx.AsyncClient,
    endpoints: Endpoints,
    registration: Registration,
    code: str,
    verifier: str,
) -> Tokens:
    """Trade an authorization `code` for tokens, proving `verifier`."""
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": registration.redirect,
        "code_verifier": verifier,
    }
    return await _grant(http, endpoints, registration, form)


async def renew(
    http: httpx.AsyncClient, endpoints: Endpoints, registration: Registration, refresh: str
) -> Tokens | None:
    """Trade a refresh token for new tokens; `None` if the server says the token is no longer
    good (`invalid_grant`: the person must sign in again, unless another τ already renewed).
    `OAuthError` for any other failure (unreachable, an HTTP error, another OAuth error), which
    leaves the sign-in as it is. A server that gives no new refresh token keeps the old one."""
    form = {"grant_type": "refresh_token", "refresh_token": refresh}
    if endpoints.scope:
        form["scope"] = endpoints.scope
    try:
        tokens = await _grant(http, endpoints, registration, form)
    except Refused as e:
        if e.code == "invalid_grant":
            return None
        raise OAuthError(f"the sign-in could not be renewed: {e}") from None
    return tokens if tokens.refresh else Tokens(tokens.access, refresh, tokens.scope)


def _seconds(value: object, default: float) -> float:
    return float(value) if isinstance(value, (int, float)) and value >= 0 else default


async def device_start(
    http: httpx.AsyncClient, endpoints: Endpoints, registration: Registration
) -> DeviceCode:
    """Ask the authorization server for a device code. `OAuthError` if it has no device
    endpoint or refuses."""
    if endpoints.device is None:
        raise OAuthError("its authorization server offers no device codes")
    form = {"resource": endpoints.resource}
    if endpoints.scope:
        form["scope"] = endpoints.scope
    data, auth = _as_client(form, registration)
    response = await _post(http, endpoints.device, data=data, auth=auth)
    if response.status_code >= _CLIENT_ERRORS:
        code, said = _error(response)
        raise Refused(code, f"its authorization server gave no device code ({said})")
    try:
        body: object = response.json()
    except ValueError:
        body = None
    given = cast("dict[str, object]", body) if isinstance(body, dict) else {}
    device, user = given.get("device_code"), given.get("user_code")
    uri = given.get("verification_uri") or given.get("verification_url")
    if not (isinstance(device, str) and isinstance(user, str) and isinstance(uri, str)):
        raise OAuthError("its authorization server answered a malformed device code")
    whole = given.get("verification_uri_complete")
    return DeviceCode(
        device,
        user,
        secure(uri, "verification_uri"),
        secure(whole, "verification_uri_complete") if isinstance(whole, str) else None,
        _seconds(given.get("interval"), 5.0),
        _seconds(given.get("expires_in"), 600.0),
    )


async def device_wait(
    http: httpx.AsyncClient, endpoints: Endpoints, registration: Registration, device: DeviceCode
) -> Tokens:
    """Ask for the device code's tokens every `interval` until the person has approved it.
    `OAuthError` if they refuse it or it runs out."""
    interval, until = device.interval, time.monotonic() + device.expires_in
    form = {"grant_type": DEVICE_GRANT, "device_code": device.device_code}
    while True:
        await asyncio.sleep(interval)
        try:
            return await _grant(http, endpoints, registration, form)
        except Refused as e:
            if e.code == "slow_down":
                interval += _SLOW_DOWN
            elif e.code == "access_denied":
                raise OAuthError("the sign-in was refused") from None
            elif e.code != "authorization_pending":
                raise
        if time.monotonic() > until:
            raise OAuthError("the code ran out before it was approved")
