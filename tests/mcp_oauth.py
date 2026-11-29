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
"""

import base64
import hashlib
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
    def __init__(
        self,
        *,
        device: bool = False,
        s256: bool = True,
        registers: bool = True,
        resource: str | None = None,
        deny: bool = False,
    ) -> None:
        super().__init__()
        self.origin = self.url.removesuffix("/mcp")
        self.device = device
        self.s256 = s256
        self.registers = registers
        self.resource = resource or self.url
        self.deny = deny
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
        if sent.removeprefix("Bearer ") in self.valid:
            super().post(request)
            return
        request.rfile.read(int(request.headers["Content-Length"]))
        self.log.append({"refused": sent})
        metadata = f"{self.origin}/.well-known/oauth-protected-resource/mcp"
        request.send_response(401)
        request.send_header(
            "WWW-Authenticate", f'Bearer resource_metadata="{metadata}", scope="tools"'
        )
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
        if parts.path == "/.well-known/oauth-protected-resource/mcp":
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
            "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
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
            self._json(request, 201, {**body, "client_id": self.clients[-1]})
            return
        form = {k: v[0] for k, v in parse_qs(raw).items()}
        self.requests.append((path.removeprefix("/"), form))
        if form.get("client_id") in self.forgotten:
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

    def _token(self, request: BaseHTTPRequestHandler, form: dict[str, str]) -> None:
        refreshing = form.get("grant_type") == "refresh_token"
        if refreshing and self.failing is not None:
            self._json(request, self.failing, {})
            return
        if refreshing and self._hold:
            self._hold = False
            self.holding.set()
            self._released.wait(10)
        problem = self._grant(form)
        if problem is None:
            self._json(request, 200, self._issue())
        else:
            self._json(request, 400, {"error": problem})

    def _grant(self, form: dict[str, str]) -> str | None:
        """Why the token request is refused (`None`: it is granted)."""
        if form.get("resource") != self.resource:
            return "invalid_target"
        kind = form.get("grant_type")
        if kind == "authorization_code":
            asked = self.codes.pop(form.get("code", ""), None)
            digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
            proof = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            fits = asked is not None and (
                asked["code_challenge"] == proof
                and asked["redirect_uri"] == form.get("redirect_uri")
                and asked["client_id"] == form.get("client_id")
            )
            return None if fits else "invalid_grant"
        if kind == "refresh_token":
            token = form.get("refresh_token", "")
            known = token in self.refresh
            self.refresh.discard(token)
            return None if known else "invalid_grant"
        if kind == "urn:ietf:params:oauth:grant-type:device_code":
            approved = self.devices.get(form.get("device_code", ""))
            pending = "invalid_grant" if approved is None else "authorization_pending"
            return None if approved else pending
        return "unsupported_grant_type"

    def _issue(self) -> dict[str, object]:
        number = next(self._ids)
        access, refresh = f"access-{number}", f"refresh-{number}"
        self.valid.add(access)
        self.refresh.add(refresh)
        return {
            "access_token": access,
            "refresh_token": refresh,
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": "tools",
        }
