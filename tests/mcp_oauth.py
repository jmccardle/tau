"""`OAuthMcp`: the test HTTP MCP server (`mcp_http`) behind OAuth, with its own authorization
server on the same port (standard library only), and `browse`, a browser's part of a sign-in.

The MCP endpoint answers 401 with a `WWW-Authenticate` naming its protected resource metadata
unless the request carries an access token in `valid`. The authorization server publishes
metadata, registers clients, redirects `/authorize` straight back with a code (the person always
approves; `deny` makes it refuse), checks PKCE, the redirect address and the `resource` at
`/token`, rotates refresh tokens, and with `device=True` gives device codes that `approve`
approves. `forget` forgets the clients it registered (or the one named): `/device` and `/token`
refuse them as `invalid_client` (`/authorize` still sends the browser back). `expire` drops
every access token (a refresh still works); `revoke` the refresh tokens too. `failing` makes
`/token` answer a refresh with that HTTP status (no OAuth error). `hold` holds the next refresh
request, before it is looked at, from the moment `holding` is set until `release`: two τ racing
to rotate one refresh token. `requests` records each request to the authorization server.

`enforce` is the client authentication (`client_secret_basic`, `client_secret_post`) the token
and device endpoints demand of a client that has a secret in `secrets` (a client registered here
gets one), and what the metadata lists; `registers_as` is what a registration says the client
authenticates by (`enforce`, else nothing). `faults` answers a GET of a path with a status and
a body (`(404, "")`: none there). `names_metadata=False` leaves the protected resource metadata
out of the 401's challenge. Tokens carry the scope they were asked for (`scopes`);
with `omits_scope` token responses leave `scope` out; with `require` a `tools/call`
needs a token whose scope has it: else 403 `insufficient_scope`.
"""

import base64
import hashlib
import io
import itertools
import json
import threading
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from mcp_http import HttpMcp

USER_CODE = "WDJB-MJHT"


def browse(url: str) -> str:
    """Open a sign-in address as a browser would: the address it is sent back to."""
    with httpx.Client(trust_env=False) as http:
        return http.get(url).headers["location"]


def arrive(address: str) -> str:
    """Follow the redirect, as a browser on τ's machine does: the page τ answers."""
    with httpx.Client(trust_env=False) as http:
        return http.get(address).text


class OAuthMcp(HttpMcp):
    def __init__(  # noqa: PLR0913 - each knob of the fake authorization server
        self,
        *,
        device: bool = False,
        s256: bool = True,
        registers: bool = True,
        resource: str | None = None,
        deny: bool = False,
        enforce: str | None = None,
        registers_as: str | None = None,
        names_metadata: bool = True,
        require: str | None = None,
        omits_scope: bool = False,
    ) -> None:
        super().__init__()
        self.origin = self.url.removesuffix("/mcp")
        self.device = device
        self.s256 = s256
        self.registers = registers
        self.resource = resource or self.url
        self.deny = deny
        self.enforce = enforce
        self.registers_as = registers_as or enforce
        self.names_metadata = names_metadata
        self.require = require
        self.omits_scope = omits_scope
        self.secrets: dict[str, str] = {}
        self.faults: dict[str, tuple[int, str]] = {}
        self.scopes: dict[str, str] = {}
        self.valid: set[str] = set()
        self.refresh: set[str] = set()
        self.codes: dict[str, dict[str, str]] = {}
        self.devices: dict[str, bool] = {}
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.failing: int | None = None
        self.clients: list[str] = []
        self.forgotten: set[str] = set()
        self.holding = threading.Event()
        self._hold = False
        self._released = threading.Event()
        self._ids = itertools.count(1)

    # The person's part

    def approve(self) -> None:
        """Approve every device code given so far."""
        self.devices = dict.fromkeys(self.devices, True)

    def forget(self, client: str | None = None) -> None:
        self.forgotten |= {client} if client is not None else set(self.clients)

    def expire(self) -> None:
        self.valid.clear()

    def revoke(self) -> None:
        self.valid.clear()
        self.refresh.clear()

    def hold(self) -> None:
        self._hold = True
        self.holding.clear()
        self._released.clear()

    def release(self) -> None:
        self._released.set()

    # The MCP endpoint

    def post(self, request: BaseHTTPRequestHandler) -> None:
        path = urlsplit(request.path).path
        if path != "/mcp":
            raw = request.rfile.read(int(request.headers["Content-Length"])).decode()
            self._authorization_server(request, path, raw)
            return
        sent = request.headers.get("Authorization", "")
        token = sent.removeprefix("Bearer ")
        raw = request.rfile.read(int(request.headers["Content-Length"]))
        if token in self.valid:
            wide = self.require is None or self.require in self.scopes.get(token, "tools").split()
            if wide or json.loads(raw).get("method") != "tools/call":
                request.rfile = io.BytesIO(raw)
                super().post(request)
                return
            self.log.append({"insufficient": sent})
            self._challenge(
                request, 403, f'Bearer error="insufficient_scope", scope="tools {self.require}"'
            )
            return
        self.log.append({"refused": sent})
        metadata = f"{self.origin}/.well-known/oauth-protected-resource/mcp"
        named = f'resource_metadata="{metadata}", ' if self.names_metadata else ""
        self._challenge(request, 401, f'Bearer {named}scope="tools"')

    def _challenge(self, request: BaseHTTPRequestHandler, status: int, header: str) -> None:
        request.send_response(status)
        request.send_header("WWW-Authenticate", header)
        request.send_header("Content-Length", "0")
        request.end_headers()

    # The authorization server

    def _json(self, request: BaseHTTPRequestHandler, status: int, body: object) -> None:
        raw = json.dumps(body).encode()
        request.send_response(status)
        request.send_header("Content-Type", "application/json")
        request.send_header("Content-Length", str(len(raw)))
        request.end_headers()
        request.wfile.write(raw)

    def get(self, request: BaseHTTPRequestHandler) -> None:
        parts = urlsplit(request.path)
        if parts.path in self.faults:
            status, body = self.faults[parts.path]
            raw = body.encode()
            request.send_response(status)
            request.send_header("Content-Length", str(len(raw)))
            request.end_headers()
            request.wfile.write(raw)
        elif parts.path == "/.well-known/oauth-protected-resource/mcp":
            self._json(
                request,
                200,
                {"resource": self.resource, "authorization_servers": [self.origin]},
            )
        elif parts.path == "/.well-known/oauth-authorization-server":
            self._json(request, 200, self._metadata())
        elif parts.path == "/authorize":
            self._authorize(request, {k: v[0] for k, v in parse_qs(parts.query).items()})
        else:
            super().get(request)

    def _metadata(self) -> dict[str, object]:
        meta: dict[str, object] = {
            "issuer": self.origin,
            "authorization_endpoint": f"{self.origin}/authorize",
            "token_endpoint": f"{self.origin}/token",
            "token_endpoint_auth_methods_supported": (
                [self.enforce] if self.enforce else ["none", "client_secret_post"]
            ),
        }
        if self.s256:
            meta["code_challenge_methods_supported"] = ["S256"]
        if self.registers:
            meta["registration_endpoint"] = f"{self.origin}/register"
        if self.device:
            meta["device_authorization_endpoint"] = f"{self.origin}/device"
        return meta

    def _authorize(self, request: BaseHTTPRequestHandler, query: dict[str, str]) -> None:
        self.requests.append(("authorize", query))
        if self.deny:
            answer = {"error": "access_denied", "state": query["state"]}
        else:
            code = f"code-{next(self._ids)}"
            self.codes[code] = query
            answer = {"code": code, "state": query["state"]}
        request.send_response(302)
        request.send_header("Location", f"{query['redirect_uri']}?{urlencode(answer)}")
        request.send_header("Content-Length", "0")
        request.end_headers()

    def _authorization_server(self, request: BaseHTTPRequestHandler, path: str, raw: str) -> None:
        if path == "/register":
            body = json.loads(raw)
            self.requests.append(("register", body))
            self.clients.append(f"client-{next(self._ids)}")
            made = {**body, "client_id": self.clients[-1]}
            if self.registers_as:
                made["token_endpoint_auth_method"] = self.registers_as
            if self.enforce:
                made["client_secret"] = self.secrets[self.clients[-1]] = f"secret-{next(self._ids)}"
            self._json(request, 201, made)
            return
        form = {k: v[0] for k, v in parse_qs(raw).items()}
        self.requests.append((path.removeprefix("/"), form))
        client = self._client(request, form)
        if client in self.forgotten or not self._authenticated(request, form, client):
            self._json(request, 401, {"error": "invalid_client"})
            return
        if path == "/device" and self.device:
            code = f"device-{next(self._ids)}"
            self.devices[code] = False
            page = f"{self.origin}/activate"
            self._json(
                request,
                200,
                {
                    "device_code": code,
                    "user_code": USER_CODE,
                    "verification_uri": page,
                    "verification_uri_complete": f"{page}?user_code={USER_CODE}",
                    "interval": 0.02,
                    "expires_in": 60,
                },
            )
        elif path == "/token":
            self._token(request, form)
        else:
            self._json(request, 404, {"error": "not_found"})

    def _client(self, request: BaseHTTPRequestHandler, form: dict[str, str]) -> str | None:
        """The client the request says it is: by `Authorization: Basic`, else its form."""
        header = request.headers.get("Authorization", "")
        if header.startswith("Basic "):
            return base64.b64decode(header.removeprefix("Basic ")).decode().split(":", 1)[0]
        return form.get("client_id")

    def _authenticated(
        self, request: BaseHTTPRequestHandler, form: dict[str, str], client: str | None
    ) -> bool:
        """Whether the client says who it is as `enforce` demands (a client with no secret here
        is only named)."""
        if self.enforce is None or client not in self.secrets:
            return True
        secret = self.secrets[client]
        header = request.headers.get("Authorization", "")
        if self.enforce == "client_secret_basic":
            return header == "Basic " + base64.b64encode(f"{client}:{secret}".encode()).decode()
        return not header and form.get("client_secret") == secret

    def _token(self, request: BaseHTTPRequestHandler, form: dict[str, str]) -> None:
        refreshing = form.get("grant_type") == "refresh_token"
        if refreshing and self.failing is not None:
            self._json(request, self.failing, {})
            return
        if refreshing and self._hold:
            self._hold = False
            self.holding.set()
            self._released.wait(10)
        problem, scope = self._grant(form, self._client(request, form))
        if problem is None:
            self._json(request, 200, self._issue(scope))
        else:
            self._json(request, 400, {"error": problem})

    def _grant(self, form: dict[str, str], client: str | None) -> tuple[str | None, str]:
        """Why the token request is refused (`None`: it is granted), and the scope it is for."""
        if form.get("resource") != self.resource:
            return "invalid_target", ""
        kind, scope = form.get("grant_type"), form.get("scope", "tools")
        if kind == "authorization_code":
            asked = self.codes.pop(form.get("code", ""), None)
            digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
            proof = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            fits = asked is not None and (
                asked["code_challenge"] == proof
                and asked["redirect_uri"] == form.get("redirect_uri")
                and asked["client_id"] == client
            )
            return (None if fits else "invalid_grant"), asked.get("scope", "tools") if asked else ""
        if kind == "refresh_token":
            token = form.get("refresh_token", "")
            known = token in self.refresh
            self.refresh.discard(token)
            return (None if known else "invalid_grant"), scope
        if kind == "urn:ietf:params:oauth:grant-type:device_code":
            approved = self.devices.get(form.get("device_code", ""))
            pending = "invalid_grant" if approved is None else "authorization_pending"
            return (None if approved else pending), scope
        return "unsupported_grant_type", ""

    def _issue(self, scope: str) -> dict[str, object]:
        number = next(self._ids)
        access, refresh = f"access-{number}", f"refresh-{number}"
        self.valid.add(access)
        self.scopes[access] = scope
        self.refresh.add(refresh)
        return {
            "access_token": access,
            "refresh_token": refresh,
            "token_type": "Bearer",
            "expires_in": 3600,
            **({} if self.omits_scope else {"scope": scope}),
        }
