"""Signing in to an HTTP MCP server with OAuth (D24 section 13): a server that wants a sign-in is
said and listed; `/mcp_login` asks its question, with a device code or through the browser (on
this machine, or pasted from another); the tokens are kept, used by a later start and renewed;
`/mcp_logout` forgets them. Against tests/mcp_oauth.py."""

import asyncio
import json
import re
import stat
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fakes import FakeProvider, Reply
from harness import Harness, scenario
from mcp_http import HttpMcp
from mcp_oauth import USER_CODE, OAuthMcp, arrive, browse

from tau import Body, CommandFailed, CursorView, Mcp, McpOAuth, McpServer, Outcome, Part, Stop

DONE = Reply([Part.Text("done")])
ECHO = Reply([Part.Call("c1", "mcp__web__echo", json.dumps({"text": "hi"}))], Stop.Tools)


def spec(server: HttpMcp, oauth: McpOAuth | None = None) -> McpServer:
    return McpServer("web", "test", "http", url=server.url, oauth=oauth)


async def start(
    tmp_path: Path, server: HttpMcp, *replies: Reply, oauth: McpOAuth | None = None
) -> Harness:
    """A session (in its own directory under `tmp_path`) with `server` configured; every
    session of one test shares the token file."""
    session = tmp_path / f"session-{len(list(tmp_path.glob('session-*')))}"
    return await Harness.create(
        session,
        provider=FakeProvider([*replies, DONE]),
        extensions=[Mcp([spec(server, oauth)], tmp_path, auth_file=tmp_path / "mcp-auth.json")],
    )


async def asked(
    h: Harness, running: "asyncio.Future[str | None] | None" = None, other_than: str | None = None
) -> str:
    """The text of the question the sign-in opens (not `other_than`, one already seen), once a
    client is told of it: the wait is for that event (the sign-in's requests are real ones), and
    for `running` to end without asking."""
    watcher = await h.connect("asking", watching=[h.cursor])
    try:
        stream = aiter(watcher)
        while True:
            heard = asyncio.ensure_future(anext(stream))
            waiting: set[asyncio.Future[Any]] = {heard}
            if running is not None:
                waiting.add(running)
            await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            if not heard.done():
                heard.cancel()
                raise AssertionError(f"the sign-in ended without asking: {running!r}")
            event = heard.result()
            if isinstance(event, CursorView) and event.cursor == h.cursor:
                texts = [q.text for q in event.questions if q.text != other_than]
                if texts:
                    return texts[0]
    finally:
        await watcher.close()


def address_in(text: str) -> str:
    """The address a question says to open."""
    found = re.search(r"^http\S+$", text, re.MULTILINE)
    assert found is not None, text
    return found.group()


async def signed_in(tmp_path: Path, server: OAuthMcp, *replies: Reply) -> Harness:
    """A session signed in to `server` through a browser on this machine."""
    h = await start(tmp_path, server, *replies)
    running = asyncio.ensure_future(h.run("mcp_login"))
    await asyncio.to_thread(arrive, browse(address_in(await asked(h))))
    assert await running == "signed in to MCP server web: 1 tools"
    return h


def outcome_of(h: Harness) -> Outcome:
    results = next(b for b in reversed(h.bodies()) if isinstance(b, Body.Results))
    return results.outcomes[0][1]


@scenario
async def test_a_server_that_wants_a_sign_in_is_said_and_listed(tmp_path: Path) -> None:
    server = OAuthMcp()
    h = await start(tmp_path, server)
    await h.send("hi")
    await h.settle()
    assert h.provider.requests[0].tools == ()
    (notice,) = h.notice_events()
    why = (
        f"MCP server web: {server.url} needs authorization (HTTP 401): sign in with "
        "/mcp_login web, or give it a token in `headers`"
    )
    assert (notice.level, notice.text) == ("warning", f"{why}; τ starts without it")
    assert await h.run("mcp") == f"web (http: {server.url}): failed: {why}"
    await h.close()
    server.close()


@scenario
async def test_signing_in_with_a_browser_on_this_machine(tmp_path: Path) -> None:
    server = OAuthMcp()
    h = await start(tmp_path, server, ECHO)
    running = asyncio.ensure_future(h.run("mcp_login", {"server": "web"}))
    text = await asked(h)
    assert text.startswith(
        f"Sign in to the MCP server web at {server.origin.removeprefix('http://')}. Open:"
    )
    back = browse(address_in(text))
    assert back.startswith("http://127.0.0.1:")
    assert "/callback?code=" in back
    page = await asyncio.to_thread(arrive, back)
    assert "Return to τ: it finishes the sign-in to the MCP server web." in page
    assert await running == "signed in to MCP server web: 1 tools"
    assert (await h.view()).questions == ()  # withdrawn: nobody answered it

    kinds = [kind for kind, _ in server.requests]
    assert kinds == ["register", "authorize", "token"]
    registered, authorize, token = (sent for _, sent in server.requests)
    assert registered["token_endpoint_auth_method"] == "none"
    assert registered["redirect_uris"] == [authorize["redirect_uri"]]
    assert authorize["code_challenge_method"] == "S256"
    assert authorize["resource"] == token["resource"] == server.url
    assert authorize["scope"] == "tools"  # what the server's challenge named

    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Ok("http: hi")
    assert str(await h.run("mcp")).splitlines() == [
        f"web (http: {server.url}): running",
        "  mcp__web__echo",
    ]
    await h.close()
    server.close()


@scenario
async def test_signing_in_by_pasting_the_address_the_browser_ended_on(tmp_path: Path) -> None:
    server = OAuthMcp()
    h = await start(tmp_path, server)
    running = asyncio.ensure_future(h.run("mcp_login", {"server": "web"}))
    text = await asked(h)
    assert "paste that address here" in text
    back = browse(address_in(text))  # a browser elsewhere: it cannot open `back`, the person can

    await h.respond("http://127.0.0.1:1/callback?code=stolen&state=another")
    again = await asked(h, other_than=text)
    assert again.startswith("(that address is from another sign-in (its state differs))\n\n")
    assert address_in(again) == address_in(text)

    await h.respond(back)
    assert await running == "signed in to MCP server web: 1 tools"
    await h.close()
    server.close()


@scenario
async def test_signing_in_with_a_device_code(tmp_path: Path) -> None:
    server = OAuthMcp(device=True)
    h = await start(tmp_path, server, ECHO)
    running = asyncio.ensure_future(h.run("mcp_login", {"server": "web"}))
    text = await asked(h)
    assert address_in(text) == f"{server.origin}/activate?user_code={USER_CODE}"
    assert f"the code {USER_CODE}" in text
    assert not running.done()
    server.approve()
    assert await running == "signed in to MCP server web: 1 tools"
    assert (await h.view()).questions == ()
    assert "authorize" not in [kind for kind, _ in server.requests]
    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Ok("http: hi")
    await h.close()
    server.close()


@scenario
async def test_the_browser_can_be_asked_for_where_device_codes_are_offered(
    tmp_path: Path,
) -> None:
    server = OAuthMcp(device=True)
    h = await start(tmp_path, server)
    running = asyncio.ensure_future(h.run("mcp_login", {"server": "web", "how": "browser"}))
    await h.respond(browse(address_in(await asked(h))))
    assert await running == "signed in to MCP server web: 1 tools"
    await h.close()
    server.close()

    plain = OAuthMcp()
    h = await start(tmp_path, plain)
    with pytest.raises(CommandFailed, match="offers no device codes"):
        await h.run("mcp_login", {"server": "web", "how": "device"})
    await h.close()
    plain.close()


@scenario
async def test_declining_the_question_cancels_and_keeps_nothing(tmp_path: Path) -> None:
    server = OAuthMcp(device=True)
    h = await start(tmp_path, server)
    for answer in ("cancel", None):
        running = asyncio.ensure_future(h.run("mcp_login"))
        await asked(h, running)
        await h.respond(answer)
        with pytest.raises(CommandFailed, match=r"^the sign-in to MCP server web was cancelled$"):
            await running
        await h.settle()
    assert not (tmp_path / "mcp-auth.json").exists()
    assert server.valid == set()
    await h.close()
    server.close()


@scenario
async def test_a_sign_in_the_person_is_refused_fails_saying_so(tmp_path: Path) -> None:
    server = OAuthMcp(deny=True)
    h = await start(tmp_path, server)
    running = asyncio.ensure_future(h.run("mcp_login"))
    await h.respond(browse(address_in(await asked(h))))
    with pytest.raises(CommandFailed, match=r"^MCP server web: the sign-in was refused"):
        await running
    await h.close()
    server.close()


@scenario
async def test_the_tokens_are_kept_private_and_a_later_start_uses_and_renews_them(
    tmp_path: Path,
) -> None:
    server = OAuthMcp()
    h = await signed_in(tmp_path, server)
    await h.close()
    kept = tmp_path / "mcp-auth.json"
    if sys.platform != "win32":
        assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    assert list(json.loads(kept.read_text())["servers"]) == [server.url]  # by address, not name

    h = await start(tmp_path, server, ECHO)  # no question: the kept token is taken
    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Ok("http: hi")
    assert h.notice_events() == []
    await h.close()

    server.expire()  # the access token ran out; the refresh token is still good
    asked_before = len(server.requests)
    h = await start(tmp_path, server, ECHO)
    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Ok("http: hi")
    (renewal,) = server.requests[asked_before:]
    assert (renewal[0], renewal[1]["grant_type"]) == ("token", "refresh_token")
    assert h.notice_events() == []
    await h.close()
    server.close()


@scenario
async def test_a_token_refused_during_a_call_is_renewed_and_the_call_made(
    tmp_path: Path,
) -> None:
    server = OAuthMcp()
    h = await signed_in(tmp_path, server, ECHO)
    server.expire()
    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Ok("http: hi")
    await h.close()
    server.close()


@scenario
async def test_a_sign_in_that_cannot_be_renewed_is_said_and_made_again(tmp_path: Path) -> None:
    server = OAuthMcp()
    h = await signed_in(tmp_path, server, ECHO)
    server.revoke()
    await h.send("go")
    await h.settle()
    again = (
        f"{server.url} no longer accepts your sign-in (HTTP 401); sign in again with /mcp_login web"
    )
    assert outcome_of(h) == Outcome.Err(f"MCP server web: {again}")
    await h.close()

    h = await start(tmp_path, server, ECHO)  # a later start says the same, as a warning
    await h.settle()
    (notice,) = h.notice_events()
    assert (notice.level, notice.text) == (
        "warning",
        f"MCP server web: {again}; τ starts without it",
    )
    registrations = [kind for kind, _ in server.requests].count("register")
    running = asyncio.ensure_future(h.run("mcp_login"))
    await h.respond(browse(address_in(await asked(h))))
    assert await running == "signed in to MCP server web: 1 tools"
    # τ is still the client it registered: the same redirect address, no second registration
    assert [kind for kind, _ in server.requests].count("register") == registrations
    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Ok("http: hi")
    await h.close()
    server.close()


@scenario
async def test_signing_out_forgets_the_tokens_and_stops_the_server(tmp_path: Path) -> None:
    server = OAuthMcp()
    h = await signed_in(tmp_path, server)
    assert await h.run("mcp_logout", {"server": "web"}) == "signed out of MCP server web"
    kept = json.loads((tmp_path / "mcp-auth.json").read_text())["servers"][server.url]
    assert kept["tokens"] is None
    assert kept["registration"]["client_id"].startswith("client-")
    assert await h.run("mcp") == (
        f"web (http: {server.url}): failed: MCP server web: signed out (/mcp_login web)"
    )
    await h.send("hi")
    await h.settle()
    assert h.provider.requests[0].tools == ()
    assert await h.run("mcp_logout", {"server": "web"}) == "MCP server web had no sign-in"
    await h.close()
    server.close()


@scenario
async def test_a_client_the_user_registered_is_used_as_configured(tmp_path: Path) -> None:
    server = OAuthMcp(registers=False)
    h = await start(tmp_path, server)
    with pytest.raises(CommandFailed, match=r'does not register clients by itself.*"clientId"'):
        await h.run("mcp_login")
    await h.close()

    mine = McpOAuth(client_id="tau-here", callback_port=_free_port(), scope="read write")
    h = await start(tmp_path, server, oauth=mine)
    running = asyncio.ensure_future(h.run("mcp_login"))
    await asyncio.to_thread(arrive, browse(address_in(await asked(h))))
    assert await running == "signed in to MCP server web: 1 tools"
    (authorize,) = [sent for kind, sent in server.requests if kind == "authorize"]
    assert authorize["client_id"] == "tau-here"
    assert authorize["redirect_uri"] == f"http://127.0.0.1:{mine.callback_port}/callback"
    assert authorize["scope"] == "read write"
    await h.close()
    server.close()


def _free_port() -> int:
    import socket  # noqa: PLC0415 - this one test's

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@scenario
async def test_metadata_that_cannot_be_trusted_is_refused(tmp_path: Path) -> None:
    other = OAuthMcp(resource="https://elsewhere.example/mcp")
    h = await start(tmp_path, other)
    with pytest.raises(
        CommandFailed, match=r"is for 'https://elsewhere.example/mcp', not for http://127"
    ):
        await h.run("mcp_login")
    await h.close()
    other.close()

    plain = OAuthMcp(s256=False)
    h = await start(tmp_path, plain)
    with pytest.raises(CommandFailed, match="does not say it supports PKCE with S256"):
        await h.run("mcp_login")
    assert (await h.view()).questions == ()
    await h.close()
    plain.close()


@scenario
async def test_a_server_no_sign_in_applies_to_is_refused_by_name(tmp_path: Path) -> None:
    server = OAuthMcp()
    token = McpServer("key", "test", "http", url=server.url, headers={"authorization": "Bearer x"})
    h = await Harness.create(
        tmp_path / "s", provider=FakeProvider([DONE]), extensions=[Mcp([token], tmp_path)]
    )
    await h.settle()
    (notice,) = h.notice_events()
    assert notice.level == "error"
    assert notice.text == (
        f"MCP server key: {server.url} refused its Authorization header (HTTP 401); "
        "τ starts without it"
    )
    with pytest.raises(CommandFailed, match="takes no sign-in: its `headers` set Authorization"):
        await h.run("mcp_login", {"server": "key"})
    await h.settle()
    with pytest.raises(CommandFailed, match=r"no MCP server 'nope' is configured"):
        await h.run("mcp_login", {"server": "nope"})
    await h.settle()
    with pytest.raises(CommandFailed, match="name the server: none is waiting for a sign-in"):
        await h.run("mcp_login")
    await h.close()
    server.close()


@scenario
async def test_a_server_at_plain_http_on_another_machine_is_never_signed_in_to(
    tmp_path: Path,
) -> None:
    # 0.0.0.0 is not this machine's name, and its port 1 refuses at once: nothing is listening
    elsewhere = McpServer("web", "test", "http", url="http://0.0.0.0:1/mcp")
    h = await Harness.create(
        tmp_path / "s",
        provider=FakeProvider([DONE]),
        extensions=[Mcp([elsewhere], tmp_path, auth_file=tmp_path / "mcp-auth.json")],
    )
    await h.settle()
    with pytest.raises(CommandFailed) as refused:
        await h.run("mcp_login", {"server": "web"})
    assert str(refused.value) == (
        "MCP server web: its address is not https (http://0.0.0.0:1/mcp); τ sends a sign-in or "
        "a token over plain http only on this machine, since on a network anyone on the way "
        "can read it"
    )
    assert (await h.view()).questions == ()
    assert not (tmp_path / "mcp-auth.json").exists()
    await h.close()

    # tokens kept for it anyway (written by hand) are never sent: the start fails saying why
    issuer = "https://as.example"
    kept = {
        "endpoints": {"issuer": issuer, "token": f"{issuer}/token", "resource": elsewhere.url},
        "registration": {"client_id": "c", "redirect": "http://127.0.0.1:1/callback"},
        "tokens": {"access": "secret"},
    }
    (tmp_path / "mcp-auth.json").write_text(json.dumps({"servers": {elsewhere.url: kept}}))
    h = await Harness.create(
        tmp_path / "s2",
        provider=FakeProvider([DONE]),
        extensions=[Mcp([elsewhere], tmp_path, auth_file=tmp_path / "mcp-auth.json")],
    )
    await h.settle()
    (notice,) = h.notice_events()
    assert "its address is not https (http://0.0.0.0:1/mcp)" in notice.text
    await h.close()


def kept_tokens(tmp_path: Path, server: OAuthMcp) -> Any:
    return json.loads((tmp_path / "mcp-auth.json").read_text())["servers"][server.url]["tokens"]


@scenario
async def test_a_renewal_that_fails_says_why_and_keeps_the_sign_in(tmp_path: Path) -> None:
    server = OAuthMcp()
    h = await signed_in(tmp_path, server, ECHO, DONE, ECHO)
    before = kept_tokens(tmp_path, server)
    server.expire()
    server.failing = 503  # the authorization server is down, not refusing the sign-in
    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Err(
        "MCP server web: the sign-in could not be renewed: its authorization server refused "
        "(HTTP 503)"
    )
    assert kept_tokens(tmp_path, server) == before

    server.failing = None  # back up: the same refresh token renews it
    await h.send("again")
    await h.settle()
    assert outcome_of(h) == Outcome.Ok("http: hi")
    await h.close()
    server.close()


@scenario
async def test_a_refresh_token_another_tau_rotated_first_is_taken_from_the_file(
    tmp_path: Path,
) -> None:
    server = OAuthMcp()
    first = await signed_in(tmp_path, server, ECHO)
    second = await start(tmp_path, server, ECHO)  # the same token file
    await second.settle()
    server.expire()
    server.hold()
    await second.send("go")  # it reads the file, then sends the refresh token: held
    assert await asyncio.to_thread(server.holding.wait, 10)
    await first.send("go")  # renews with the same refresh token, and rotates it
    await first.settle()
    assert outcome_of(first) == Outcome.Ok("http: hi")
    server.release()
    await second.settle()  # its refresh is invalid_grant now: it takes what the first one wrote
    assert outcome_of(second) == Outcome.Ok("http: hi")
    refreshes = [s for kind, s in server.requests if s.get("grant_type") == "refresh_token"]
    assert len(refreshes) == 2
    assert refreshes[0]["refresh_token"] == refreshes[1]["refresh_token"]
    await first.close()
    await second.close()
    server.close()


@scenario
async def test_two_sign_ins_at_once_both_keep_their_tokens(tmp_path: Path) -> None:
    one, two = OAuthMcp(), OAuthMcp()
    a, b = await start(tmp_path, one), await start(tmp_path, two)  # one token file
    running = [asyncio.ensure_future(h.run("mcp_login")) for h in (a, b)]
    texts = await asyncio.gather(asked(a, running[0]), asked(b, running[1]))
    for text in texts:
        await asyncio.to_thread(arrive, browse(address_in(text)))
    assert await asyncio.gather(*running) == ["signed in to MCP server web: 1 tools"] * 2
    kept = json.loads((tmp_path / "mcp-auth.json").read_text())["servers"]
    assert sorted(kept) == sorted([one.url, two.url])
    assert all(grant["tokens"]["access"] in one.valid | two.valid for grant in kept.values())
    lock = tmp_path / "mcp-auth.json.lock"  # the lock τ holds while it changes the file
    if sys.platform != "win32":
        assert stat.S_IMODE(lock.stat().st_mode) == 0o600
    for h in (a, b):
        await h.close()
    one.close()
    two.close()


@scenario
async def test_a_browser_s_idle_connection_does_not_hold_up_the_sign_in(tmp_path: Path) -> None:
    server = OAuthMcp()
    h = await start(tmp_path, server)
    running = asyncio.ensure_future(h.run("mcp_login"))
    text = await asked(h)
    redirect = parse_qs(urlsplit(address_in(text)).query)["redirect_uri"][0]
    # a browser's preconnect: open, and never a byte sent
    _, idle = await asyncio.open_connection("127.0.0.1", urlsplit(redirect).port)
    await asyncio.to_thread(arrive, browse(address_in(text)))
    began = time.monotonic()
    assert await running == "signed in to MCP server web: 1 tools"
    assert time.monotonic() - began < 3  # the listener waited 30 s for it before
    idle.close()
    await h.close()
    server.close()


@scenario
async def test_a_registration_the_server_forgot_is_made_again(tmp_path: Path) -> None:
    server = OAuthMcp(device=True)
    h = await start(tmp_path, server)
    running = asyncio.ensure_future(h.run("mcp_login"))
    await asked(h, running)
    server.approve()
    assert await running == "signed in to MCP server web: 1 tools"
    await h.run("mcp_logout", {"server": "web"})
    server.forget()  # the registration expired there

    running = asyncio.ensure_future(h.run("mcp_login", {"server": "web"}))  # invalid_client
    text = await asked(h, running)
    assert f"the code {USER_CODE}" in text  # not the browser: the new client gets device codes
    server.approve()
    assert await running == "signed in to MCP server web: 1 tools"
    old, new = server.clients
    kept = json.loads((tmp_path / "mcp-auth.json").read_text())["servers"][server.url]
    assert kept["registration"]["client_id"] == new != old
    await h.close()

    # through the browser, the token endpoint is where it is found
    server.forget()
    h = await start(tmp_path, server)
    await h.run("mcp_logout", {"server": "web"})
    running = asyncio.ensure_future(h.run("mcp_login", {"server": "web", "how": "browser"}))
    first = await asked(h, running)
    await asyncio.to_thread(arrive, browse(address_in(first)))
    again = await asked(h, running, other_than=first)  # the new client's address, asked again
    assert parse_qs(urlsplit(address_in(again)).query)["client_id"] == [server.clients[-1]]
    await asyncio.to_thread(arrive, browse(address_in(again)))
    assert await running == "signed in to MCP server web: 1 tools"
    assert len(server.clients) == 3
    await h.close()
    server.close()


@scenario
async def test_a_configured_client_the_server_does_not_know_is_a_settings_error(
    tmp_path: Path,
) -> None:
    server = OAuthMcp(device=True)
    server.forget("tau-here")
    h = await start(tmp_path, server, oauth=McpOAuth(client_id="tau-here"))
    running = asyncio.ensure_future(h.run("mcp_login"))
    # the device endpoint does not know it: the browser is the way, and the token endpoint's
    # verdict is the one that counts
    text = await asked(h, running)
    assert "the code" not in text
    await h.respond(browse(address_in(text)))
    with pytest.raises(CommandFailed) as refused:
        await running
    assert str(refused.value) == (
        'MCP server web: its authorization server does not know the client its "oauth" settings '
        "name ('tau-here': its authorization server refused (invalid_client))"
    )
    await h.settle()
    with pytest.raises(CommandFailed) as chosen:  # asked for device codes, the verdict is theirs
        await h.run("mcp_login", {"how": "device"})
    assert str(chosen.value) == (
        'MCP server web: its authorization server does not know the client its "oauth" settings '
        "name ('tau-here': its authorization server gave no device code (invalid_client))"
    )
    assert server.clients == []  # nothing registered in its place
    await h.close()
    server.close()


def corrupt(tmp_path: Path) -> None:
    (tmp_path / "mcp-auth.json").write_text("{ not json")


@scenario
async def test_a_corrupt_token_file_does_not_break_a_server_that_needs_no_sign_in(
    tmp_path: Path,
) -> None:
    plain = HttpMcp()
    corrupt(tmp_path)
    h = await start(tmp_path, plain, ECHO)
    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Ok("http: hi")
    assert h.notice_events() == []
    await h.close()
    plain.close()

    # a server that does want a token says why a sign-in it may have had was not used
    server = OAuthMcp()
    h = await start(tmp_path, server)
    await h.settle()
    (notice,) = h.notice_events()
    file = tmp_path / "mcp-auth.json"
    assert notice.text == (
        f"MCP server web: {server.url} needs authorization (HTTP 401; the token file could not "
        f"be used: {file} is not a token file; delete it and sign in again): sign in with "
        "/mcp_login web, or give it a token in `headers`; τ starts without it"
    )
    await h.close()
    server.close()


@scenario
async def test_a_signed_in_server_reads_the_token_file_only_when_its_token_is_refused(
    tmp_path: Path,
) -> None:
    server = OAuthMcp()
    h = await signed_in(tmp_path, server, ECHO, DONE, ECHO)
    corrupt(tmp_path)  # a request that is not refused reads nothing
    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Ok("http: hi")
    server.expire()  # a refusal does, and says what it found
    await h.send("again")
    await h.settle()
    assert outcome_of(h) == Outcome.Err(
        f"MCP server web: {tmp_path / 'mcp-auth.json'} is not a token file; delete it and "
        "sign in again"
    )
    await h.close()
    server.close()


def scope_of(text: str) -> set[str]:
    """The scopes the question's address asks for."""
    return set(parse_qs(urlsplit(address_in(text)).query)["scope"][0].split())


@scenario
async def test_a_call_that_wants_more_scope_is_said_and_the_next_sign_in_asks_for_both(
    tmp_path: Path,
) -> None:
    server = OAuthMcp()
    h = await signed_in(tmp_path, server, ECHO, DONE, ECHO)
    server.require = "write"
    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Err(
        f"MCP server web: {server.url} refused the request for want of scope (HTTP 403); "
        "/mcp_login web signs in again, asking for what it names"
    )
    assert (await h.view()).questions == (), "nothing signs in by itself"

    registrations = [kind for kind, _ in server.requests].count("register")
    running = asyncio.ensure_future(h.run("mcp_login"))  # no name: it is the one that needs it
    text = await asked(h, running)
    assert scope_of(text) == {"tools", "write"}
    await h.respond(browse(address_in(text)))
    assert await running == "signed in to MCP server web: 1 tools"
    assert [kind for kind, _ in server.requests].count("register") == registrations
    await h.send("again")
    await h.settle()
    assert outcome_of(h) == Outcome.Ok("http: hi")
    await h.close()
    server.close()


@scenario
async def test_a_step_up_asks_for_what_was_requested_when_the_token_names_no_scope(
    tmp_path: Path,
) -> None:
    server = OAuthMcp(omits_scope=True)  # RFC 6749 section 5.1: the scope is then as requested
    h = await signed_in(tmp_path, server, ECHO)
    server.require = "write"
    await h.send("go")
    await h.settle()
    running = asyncio.ensure_future(h.run("mcp_login"))
    assert scope_of(await asked(h, running)) == {"tools", "write"}
    await h.respond(None)
    with pytest.raises(CommandFailed):
        await running
    await h.close()
    server.close()


@scenario
async def test_a_token_in_headers_that_lacks_scope_is_told_so_not_to_sign_in(
    tmp_path: Path,
) -> None:
    server = OAuthMcp(require="write")
    server.valid.add("mine")
    keyed = McpServer(
        "web", "test", "http", url=server.url, headers={"authorization": "Bearer mine"}
    )
    h = await Harness.create(
        tmp_path / "s",
        provider=FakeProvider([ECHO, DONE]),
        extensions=[Mcp([keyed], tmp_path)],
    )
    await h.send("go")
    await h.settle()
    assert outcome_of(h) == Outcome.Err(
        f"MCP server web: {server.url} refused its Authorization header (HTTP 403)"
    )
    await h.close()
    server.close()


@scenario
async def test_a_confidential_client_authenticates_at_the_device_endpoint_too(
    tmp_path: Path,
) -> None:
    for method in ("client_secret_basic", "client_secret_post"):
        server = OAuthMcp(device=True, registers=False, enforce=method)
        server.secrets["tau-here"] = "s3cret"
        mine = McpOAuth(client_id="tau-here", client_secret="s3cret")
        h = await start(tmp_path, server, oauth=mine)
        running = asyncio.ensure_future(h.run("mcp_login", {"how": "device"}))
        await asked(h, running)
        server.approve()
        assert await running == "signed in to MCP server web: 1 tools"
        await h.close()
        server.close()
        (tmp_path / "mcp-auth.json").unlink()


@scenario
async def test_a_client_secret_the_server_takes_no_way_of_is_refused_saying_so(
    tmp_path: Path,
) -> None:
    server = OAuthMcp(registers=False, enforce="private_key_jwt")
    mine = McpOAuth(client_id="tau-here", client_secret="s3cret")
    h = await start(tmp_path, server, oauth=mine)
    with pytest.raises(CommandFailed, match="takes neither client_secret_basic nor client_secret"):
        await h.run("mcp_login")
    assert (await h.view()).questions == ()
    await h.close()
    server.close()


@scenario
async def test_a_client_registered_for_basic_authentication_signs_in_and_renews(
    tmp_path: Path,
) -> None:
    server = OAuthMcp(enforce="client_secret_basic")  # registers τ for it, and demands it
    h = await signed_in(tmp_path, server, ECHO)
    kept = json.loads((tmp_path / "mcp-auth.json").read_text())["servers"][server.url]
    assert kept["registration"]["auth_method"] == "client_secret_basic"
    assert kept["registration"]["client_secret"].startswith("secret-")
    server.expire()
    await h.send("go")  # the refresh is made as that client too
    await h.settle()
    assert outcome_of(h) == Outcome.Ok("http: hi")
    await h.close()
    server.close()

    other = OAuthMcp(registers_as="private_key_jwt")
    h = await start(tmp_path, other)
    with pytest.raises(CommandFailed, match="client authentication 'private_key_jwt', which τ"):
        await h.run("mcp_login")
    await h.close()
    other.close()


PRM = "/.well-known/oauth-protected-resource/mcp"
AS = "/.well-known/oauth-authorization-server"


@scenario
async def test_metadata_that_cannot_be_read_is_an_error_naming_the_address(tmp_path: Path) -> None:
    server = OAuthMcp()
    h = await start(tmp_path, server)
    for fault, said in [
        ((503, ""), f"{server.origin}{PRM} answered HTTP 503, not its metadata"),
        ((200, "not json"), f"{server.origin}{PRM} answered something that is not a JSON object"),
        ((404, ""), f"its resource metadata address {server.origin}{PRM} answered HTTP 404"),
    ]:
        server.faults[PRM] = fault
        with pytest.raises(CommandFailed) as refused:
            await h.run("mcp_login")
        assert str(refused.value) == f"MCP server web: {said}"
        await h.settle()
    del server.faults[PRM]
    for fault, said in [
        ((429, ""), f"{server.origin}{AS} answered HTTP 429, not its metadata"),
        ((404, ""), "it offers no OAuth sign-in τ can find"),
    ]:
        server.faults[AS] = fault
        with pytest.raises(CommandFailed, match=re.escape(said)):
            await h.run("mcp_login")
        await h.settle()
    await h.close()
    server.close()


@scenario
async def test_a_server_that_publishes_no_metadata_is_its_own_authorization_server(
    tmp_path: Path,
) -> None:
    server = OAuthMcp(names_metadata=False)  # its 401 names none: the well-known addresses
    server.faults[PRM] = (404, "")
    h = await start(tmp_path, server)
    running = asyncio.ensure_future(h.run("mcp_login"))
    await h.respond(browse(address_in(await asked(h, running))))
    assert await running == "signed in to MCP server web: 1 tools"
    await h.run("mcp_logout", {"server": "web"})
    server.faults[PRM] = (503, "")  # not 404: it may well publish some
    with pytest.raises(CommandFailed, match=r"answered HTTP 503"):
        await h.run("mcp_login", {"server": "web"})
    await h.close()
    server.close()


@scenario
async def test_a_callback_port_set_after_a_registration_registers_again_at_that_port(
    tmp_path: Path,
) -> None:
    server = OAuthMcp()
    h = await signed_in(tmp_path, server)
    await h.close()
    port = _free_port()
    h = await start(tmp_path, server, oauth=McpOAuth(callback_port=port))
    await h.run("mcp_logout", {"server": "web"})
    running = asyncio.ensure_future(h.run("mcp_login", {"server": "web"}))
    text = await asked(h, running)
    redirect = parse_qs(urlsplit(address_in(text)).query)["redirect_uri"][0]
    assert redirect == f"http://127.0.0.1:{port}/callback"
    await asyncio.to_thread(arrive, browse(address_in(text)))  # the listener is at that port
    assert await running == "signed in to MCP server web: 1 tools"
    assert [kind for kind, _ in server.requests].count("register") == 2
    await h.close()
    server.close()


@scenario
async def test_signing_out_ends_the_servers_session_with_the_token_it_knows(
    tmp_path: Path,
) -> None:
    server = OAuthMcp()
    h = await signed_in(tmp_path, server)
    access = kept_tokens(tmp_path, server)["access"]
    await h.run("mcp_logout", {"server": "web"})
    assert server.deleted_with == [f"Bearer {access}"]
    await h.close()
    server.close()


@scenario
async def test_a_refresh_that_finishes_after_another_tau_signed_out_does_not_sign_in_again(
    tmp_path: Path,
) -> None:
    server = OAuthMcp()
    first = await signed_in(tmp_path, server, ECHO)
    second = await start(tmp_path, server, ECHO, DONE)  # the same token file
    await second.settle()
    server.expire()
    server.hold()
    await second.send("go")  # its refresh is out, held at the authorization server
    assert await asyncio.to_thread(server.holding.wait, 10)
    await first.run("mcp_logout", {"server": "web"})  # the other τ signs out meanwhile
    server.release()
    await second.settle()
    assert isinstance(outcome_of(second), Outcome.Err)
    assert kept_tokens(tmp_path, server) is None, "the refresh did not write its tokens back"
    await first.close()
    await second.close()
    server.close()
