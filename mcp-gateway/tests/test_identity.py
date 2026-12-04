"""The OAuth sign-in, driven the way claude.ai does it: discovery from the 401, dynamic
client registration, /authorize, the sign-in page, then tokens on /mcp."""

import base64
import errno
import hashlib
import json
import os
import select
import stat
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from mcp.shared.auth import OAuthClientInformationFull
from starlette.requests import Request
from starlette.testclient import TestClient

from mcp_gateway.app import create_app
from mcp_gateway.identity import GatewayOAuth, TokenStore
from mcp_gateway.identity.rules import (
    ACCESS_TOKEN_TTL_S,
    FAILURE_WINDOW_S,
    MAX_FAILURES,
    MAX_FAILURES_ALL,
    MAX_TRIES_PER_SIGN_IN,
)
from mcp_gateway.identity.sign_in import _source
from mcp_gateway.infra.settings import Settings, StartupError

HOST = "mcp.example.com"
RESOURCE = f"https://{HOST}/mcp"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
PASSPHRASE = "correct horse battery staple"
RAW_TOKEN = "s" * 32
VERIFIER = "v" * 64
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest())
    .decode()
    .rstrip("=")
)
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "Host": HOST,
}


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def settings(state_dir: Path) -> Settings:
    return Settings(
        oauth_passphrase=PASSPHRASE,
        state_dir=state_dir,
        public_host=HOST,
    )


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    # The SDK checks code and token expiry against the real clock.
    monkeypatch.setattr("time.time", clock)
    return clock


@pytest.fixture
def make_client(tmp_path: Path, clock: Clock):
    clients = []

    def make() -> TestClient:
        oauth = GatewayOAuth(settings(tmp_path), clock=clock)
        client = TestClient(
            create_app(settings(tmp_path), oauth=oauth),
            base_url=f"https://{HOST}",
            follow_redirects=False,
            # Requests come through the local cloudflared.
            client=("127.0.0.1", 50000),
        )
        client.__enter__()
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def client(make_client) -> TestClient:
    return make_client()


def list_tools(client: TestClient, access_token: str | None) -> httpx.Response:
    headers = {
        **MCP_HEADERS,
        **({"Authorization": f"Bearer {access_token}"} if access_token else {}),
    }
    return client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )


def register(client: TestClient, redirect_uri: str = CALLBACK) -> dict:
    response = client.post(
        "/register",
        json={
            "client_name": "Claude",
            "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    return response.json() | {"status": response.status_code}


def start_sign_in(client: TestClient, client_id: str, **overrides) -> httpx.Response:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "state": "state-123",
        "scope": "agents",
        "resource": RESOURCE,
    } | overrides
    return client.get("/authorize", params=params)


def login_request_id(response: httpx.Response) -> str:
    assert response.status_code == 302, response.text
    location = urlsplit(response.headers["location"])
    assert (location.netloc, location.path) == (HOST, "/login")
    return parse_qs(location.query)["request"][0]


def sign_in(
    client: TestClient,
    request_id: str,
    passphrase: str = PASSPHRASE,
    source: str = "198.51.100.7",
) -> httpx.Response:
    # Cloudflare sets CF-Connecting-IP to the address it saw.
    return client.post(
        "/login",
        data={"request": request_id, "passphrase": passphrase},
        headers={"CF-Connecting-IP": source},
    )


def code_from(response: httpx.Response) -> str:
    assert response.status_code == 302, response.text
    location = urlsplit(response.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == CALLBACK
    query = parse_qs(location.query)
    assert query["state"] == ["state-123"]
    return query["code"][0]


def exchange(client: TestClient, client_id: str, code: str) -> httpx.Response:
    return client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CALLBACK,
            "client_id": client_id,
            "code_verifier": VERIFIER,
            "resource": RESOURCE,
        },
    )


def refresh(client: TestClient, client_id: str, refresh_token: str) -> httpx.Response:
    return client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        },
    )


def connect(client: TestClient) -> tuple[str, dict]:
    """The whole sign-in; returns the client id and the token response."""
    client_id = register(client)["client_id"]
    code = code_from(
        sign_in(client, login_request_id(start_sign_in(client, client_id)))
    )
    response = exchange(client, client_id, code)
    assert response.status_code == 200, response.text
    return client_id, response.json()


# --- Discovery --------------------------------------------------------------------------


def test_discovery_starts_from_the_401(client: TestClient) -> None:
    response = list_tools(client, None)
    assert response.status_code == 401
    metadata_url = (
        response.headers["www-authenticate"].split('resource_metadata="')[1].rstrip('"')
    )
    resource = client.get(urlsplit(metadata_url).path).json()
    # claude.ai needs `resource` to be the connector URL exactly, and uses the first server.
    assert resource["resource"] == RESOURCE
    assert resource["authorization_servers"][0] == f"https://{HOST}"
    assert resource["scopes_supported"] == ["agents"]

    server = client.get("/.well-known/oauth-authorization-server").json()
    assert server["issuer"] == f"https://{HOST}"
    assert server["registration_endpoint"] == f"https://{HOST}/register"
    assert server["code_challenge_methods_supported"] == ["S256"]


# --- The whole sign-in ------------------------------------------------------------------


def test_signing_in_gives_tokens_that_open_the_mcp_endpoint(client: TestClient) -> None:
    _, tokens = connect(client)
    assert tokens["token_type"] == "Bearer"
    assert tokens["expires_in"] == ACCESS_TOKEN_TTL_S
    assert tokens["refresh_token"]
    assert list_tools(client, tokens["access_token"]).status_code == 200


def test_the_sign_in_page_says_who_asks_and_where_it_returns(
    client: TestClient,
) -> None:
    client_id = register(client)["client_id"]
    request_id = login_request_id(start_sign_in(client, client_id))
    page = client.get("/login", params={"request": request_id})
    assert page.status_code == 200
    assert "<strong>Claude</strong> wants to control" in page.text
    assert "you go back to <strong>claude.ai</strong>" in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert (
        "form-action 'self' https://claude.ai"
        in page.headers["content-security-policy"]
    )
    assert page.headers["cache-control"] == "no-store"


def test_a_client_name_cannot_inject_markup(client: TestClient) -> None:
    response = client.post(
        "/register",
        json={
            "client_name": "<script>x</script>",
            "redirect_uris": [CALLBACK],
            "token_endpoint_auth_method": "none",
        },
    )
    request_id = login_request_id(start_sign_in(client, response.json()["client_id"]))
    page = client.get("/login", params={"request": request_id}).text
    assert "<script>" not in page and "&lt;script&gt;" in page


def test_tokens_survive_a_restart(make_client) -> None:
    client_id, tokens = connect(make_client())
    restarted = make_client()
    assert list_tools(restarted, tokens["access_token"]).status_code == 200
    assert refresh(restarted, client_id, tokens["refresh_token"]).status_code == 200


def test_only_hashes_reach_the_disk(client: TestClient, tmp_path: Path) -> None:
    _, tokens = connect(client)
    state = tmp_path / "oauth.json"
    if os.name == "posix":
        assert stat.S_IMODE(state.stat().st_mode) == 0o600
    text = state.read_text()
    assert tokens["access_token"] not in text and tokens["refresh_token"] not in text
    assert hashlib.sha256(tokens["access_token"].encode()).hexdigest() in text


# --- Refresh, expiry, revocation --------------------------------------------------------


def test_refresh_replaces_both_tokens(client: TestClient) -> None:
    client_id, first = connect(client)
    response = refresh(client, client_id, first["refresh_token"])
    assert response.status_code == 200, response.text
    second = response.json()
    assert second["refresh_token"] != first["refresh_token"]
    assert list_tools(client, second["access_token"]).status_code == 200
    # The old pair is gone; claude.ai is told with invalid_grant, as its docs require.
    assert list_tools(client, first["access_token"]).status_code == 401
    reused = refresh(client, client_id, first["refresh_token"])
    assert (reused.status_code, reused.json()["error"]) == (400, "invalid_grant")


def test_an_expired_access_token_is_refused_and_refresh_still_works(
    client: TestClient, clock: Clock
) -> None:
    client_id, tokens = connect(client)
    clock.now += ACCESS_TOKEN_TTL_S + 1
    assert list_tools(client, tokens["access_token"]).status_code == 401
    renewed = refresh(client, client_id, tokens["refresh_token"]).json()
    assert list_tools(client, renewed["access_token"]).status_code == 200


def test_a_refresh_token_lasts_the_configured_days(
    tmp_path: Path, clock: Clock
) -> None:
    configured = settings(tmp_path).model_copy(update={"refresh_token_days": 2})
    oauth = GatewayOAuth(configured, clock=clock)
    with TestClient(
        create_app(configured, oauth=oauth),
        base_url=f"https://{HOST}",
        follow_redirects=False,
        client=("127.0.0.1", 50000),
    ) as client:
        client_id, tokens = connect(client)
        clock.now += 2 * 24 * 3600 - 1
        renewed = refresh(client, client_id, tokens["refresh_token"])
        assert renewed.status_code == 200, renewed.text
        # Each refresh starts the days again; unused for longer, the sign-in ends.
        clock.now += 2 * 24 * 3600 + 1
        expired = refresh(client, client_id, renewed.json()["refresh_token"])
        assert (expired.status_code, expired.json()["error"]) == (400, "invalid_grant")


def test_a_refresh_token_belongs_to_its_client(client: TestClient) -> None:
    _, tokens = connect(client)
    other = register(client)["client_id"]
    response = refresh(client, other, tokens["refresh_token"])
    assert (response.status_code, response.json()["error"]) == (400, "invalid_grant")


def test_revoking_ends_both_tokens(client: TestClient) -> None:
    client_id, tokens = connect(client)
    # The SDK's revocation form requires client_secret, even empty for a public client.
    response = client.post(
        "/revoke",
        data={
            "token": tokens["refresh_token"],
            "client_id": client_id,
            "client_secret": "",
        },
    )
    assert response.status_code == 200
    assert list_tools(client, tokens["access_token"]).status_code == 401
    assert (
        refresh(client, client_id, tokens["refresh_token"]).json()["error"]
        == "invalid_grant"
    )


# --- Refusals ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://evil.example/callback",
        "https://claude.ai/api/mcp/auth_callback/x",
        "http://claude.ai/api/mcp/auth_callback",
        "http://localhost:3118/callback",
    ],
)
def test_only_claudes_callback_can_be_registered(
    client: TestClient, redirect_uri: str
) -> None:
    # Otherwise anyone could register their own callback and phish the passphrase's code.
    response = register(client, redirect_uri)
    assert (response["status"], response["error"]) == (400, "invalid_redirect_uri")


def test_a_wrong_passphrase_issues_nothing(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    client_id = register(client)["client_id"]
    request_id = login_request_id(start_sign_in(client, client_id))
    with caplog.at_level("WARNING", logger="mcp_gateway.identity"):
        response = sign_in(client, request_id, "wrong passphrase!")
    assert response.status_code == 403
    assert "Wrong passphrase." in response.text
    assert PASSPHRASE not in caplog.text and "wrong passphrase!" not in caplog.text
    # The same sign-in can still be finished with the right one.
    assert code_from(sign_in(client, request_id))


def test_a_sign_in_link_dies_after_a_few_wrong_passphrases(client: TestClient) -> None:
    client_id = register(client)["client_id"]
    request_id = login_request_id(start_sign_in(client, client_id))
    for _ in range(MAX_TRIES_PER_SIGN_IN - 1):
        assert (
            "Wrong passphrase." in sign_in(client, request_id, "guess guess guess").text
        )
    last = sign_in(client, request_id, "guess guess guess")
    assert last.status_code == 403 and "Connect again" in last.text
    # Not even the right passphrase finishes it now.
    assert sign_in(client, request_id).status_code == 400


def test_wrong_passphrases_lock_out_their_source_only(
    client: TestClient, clock: Clock
) -> None:
    # Anyone can start a sign-in, so a global lock would let a stranger keep the owner out.
    client_id = register(client)["client_id"]
    guesser = "203.0.113.9"
    for _ in range(MAX_FAILURES // MAX_TRIES_PER_SIGN_IN):
        request_id = login_request_id(start_sign_in(client, client_id))
        for _ in range(MAX_TRIES_PER_SIGN_IN):
            assert (
                sign_in(
                    client, request_id, "guess guess guess", source=guesser
                ).status_code
                == 403
            )
    request_id = login_request_id(start_sign_in(client, client_id))
    # Even the right passphrase is refused from there now,
    assert sign_in(client, request_id, source=guesser).status_code == 429
    # but the owner, elsewhere, signs in.
    assert code_from(sign_in(client, request_id))

    clock.now += FAILURE_WINDOW_S + 1
    request_id = login_request_id(start_sign_in(client, client_id))
    assert code_from(sign_in(client, request_id, source=guesser))


def guess(client: TestClient, client_id: str, sources: list[str], times: int) -> None:
    """`times` wrong passphrases, spread over fresh sign-ins and the given sources."""
    for n in range(times):
        if n % MAX_TRIES_PER_SIGN_IN == 0:
            request_id = login_request_id(start_sign_in(client, client_id))
        assert (
            sign_in(
                client,
                request_id,
                "guess guess guess",
                source=sources[n % len(sources)],
            ).status_code
            == 403
        )


def test_changing_addresses_buys_a_bounded_number_of_guesses(
    client: TestClient, clock: Clock
) -> None:
    client_id = register(client)["client_id"]
    sources = [f"203.0.113.{n}" for n in range(1, 101)]
    guess(client, client_id, sources, MAX_FAILURES_ALL)
    # Every sign-in stops, the owner's too, until the guesses age out; tokens keep working.
    request_id = login_request_id(start_sign_in(client, client_id))
    assert sign_in(client, request_id).status_code == 429
    clock.now += FAILURE_WINDOW_S + 1
    request_id = login_request_id(start_sign_in(client, client_id))
    assert code_from(sign_in(client, request_id))


def test_ipv6_addresses_count_by_64(client: TestClient) -> None:
    client_id = register(client)["client_id"]
    guess(
        client, client_id, [f"2001:db8:1:2::{n:x}" for n in range(1, 11)], MAX_FAILURES
    )
    request_id = login_request_id(start_sign_in(client, client_id))
    assert sign_in(client, request_id, source="2001:db8:1:2:ffff::1").status_code == 429
    assert code_from(sign_in(client, request_id, source="2001:db8:1:3::1"))


def test_the_address_header_counts_only_from_the_tunnel() -> None:
    # Without cloudflared in front, anyone could set CF-Connecting-IP to a fresh value.
    def source(peer: str) -> str:
        headers = [(b"cf-connecting-ip", b"203.0.113.7")]
        return _source(
            Request({"type": "http", "headers": headers, "client": (peer, 50000)})
        )

    assert source("127.0.0.1") == "203.0.113.7"
    assert source("192.168.1.50") == "192.168.1.50"


def test_behind_another_proxy_the_address_is_the_one_it_added() -> None:
    # nginx or Caddy on this host: the client may send its own X-Forwarded-For, which the
    # proxy appends to.
    def source(peer: str, forwarded: str) -> str:
        headers = [(b"x-forwarded-for", forwarded.encode())]
        return _source(
            Request({"type": "http", "headers": headers, "client": (peer, 50000)})
        )

    assert source("127.0.0.1", "10.9.9.9, 203.0.113.8") == "203.0.113.8"
    assert source("192.168.1.50", "203.0.113.8") == "192.168.1.50"
    # A value that isn't an address can't be a fresh key per guess.
    assert source("127.0.0.1", "guess-1") == "127.0.0.1"


def test_only_the_tunnel_reaches_the_sign_in(tmp_path: Path, clock: Clock) -> None:
    # The gateway listens on the LAN for enrollment; the rest is for cloudflared only.
    oauth = GatewayOAuth(settings(tmp_path), clock=clock)
    with TestClient(
        create_app(settings(tmp_path), oauth=oauth),
        base_url=f"https://{HOST}",
        follow_redirects=False,
        client=("192.168.1.50", 50000),
    ) as direct:
        assert direct.post("/register", json={}).status_code == 404
        assert direct.get("/login").status_code == 404
        assert direct.get("/.well-known/oauth-authorization-server").status_code == 404


def test_a_sign_in_link_works_once_and_expires(
    client: TestClient, clock: Clock
) -> None:
    client_id = register(client)["client_id"]
    request_id = login_request_id(start_sign_in(client, client_id))
    code_from(sign_in(client, request_id))
    assert sign_in(client, request_id).status_code == 400

    request_id = login_request_id(start_sign_in(client, client_id))
    clock.now += 601
    response = client.get("/login", params={"request": request_id})
    assert response.status_code == 400 and "expired" in response.text
    assert client.get("/login", params={"request": "made-up"}).status_code == 400


def test_a_code_is_good_for_one_exchange(client: TestClient) -> None:
    client_id = register(client)["client_id"]
    code = code_from(
        sign_in(client, login_request_id(start_sign_in(client, client_id)))
    )
    assert exchange(client, client_id, code).status_code == 200
    second = exchange(client, client_id, code)
    assert (second.status_code, second.json()["error"]) == (400, "invalid_grant")


def test_the_code_needs_the_pkce_verifier(client: TestClient) -> None:
    client_id = register(client)["client_id"]
    code = code_from(
        sign_in(client, login_request_id(start_sign_in(client, client_id)))
    )
    response = client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CALLBACK,
            "client_id": client_id,
            "code_verifier": "w" * 64,
        },
    )
    assert (response.status_code, response.json()["error"]) == (400, "invalid_grant")


def test_tokens_for_another_resource_are_refused(client: TestClient) -> None:
    client_id = register(client)["client_id"]
    response = start_sign_in(
        client, client_id, resource="https://other.example.com/mcp"
    )
    location = parse_qs(urlsplit(response.headers["location"]).query)
    assert location["error"] == ["invalid_target"]


def test_signing_in_without_a_resource_still_works(client: TestClient) -> None:
    # RFC 8707's resource is optional; the token is for this server either way.
    client_id = register(client)["client_id"]
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "state": "state-123",
    }
    code = code_from(
        sign_in(client, login_request_id(client.get("/authorize", params=params)))
    )
    tokens = exchange(client, client_id, code).json()
    assert list_tools(client, tokens["access_token"]).status_code == 200


def test_unfinished_registrations_are_not_written_down(
    client: TestClient, tmp_path: Path
) -> None:
    for _ in range(3):
        register(client)
    assert not (tmp_path / "oauth.json").exists()
    connect(client)
    assert len(json.loads((tmp_path / "oauth.json").read_text())["clients"]) == 1


def test_an_unreadable_state_file_stops_startup_with_the_fix(tmp_path: Path) -> None:
    (tmp_path / "oauth.json").write_text("{not json")
    with pytest.raises(RuntimeError, match="Deleting it signs the connector out"):
        GatewayOAuth(settings(tmp_path))


# --- The state file ---------------------------------------------------------------------

TOKEN_HASH = "a" * 64
CLIENT_SECRET = "hunter2-hunter2-hunter2"


def state_file(change=lambda state: None) -> dict:
    """A valid oauth.json, then `change` applied to it."""
    state = {
        "clients": {
            "c1": {
                "client_id": "c1",
                "redirect_uris": [CALLBACK],
                "token_endpoint_auth_method": "none",
            }
        },
        "tokens": {
            TOKEN_HASH: {
                "kind": "refresh",
                "client_id": "c1",
                "grant": "g1",
                "scopes": ["agents"],
                "expires_at": 1_900_000_000,
            },
        },
    }
    change(state)
    return state


def test_a_valid_state_file_loads(tmp_path: Path) -> None:
    (tmp_path / "oauth.json").write_text(json.dumps(state_file()))
    store = GatewayOAuth(settings(tmp_path)).store
    assert set(store.clients) == {"c1"}
    assert store.tokens[TOKEN_HASH]["grant"] == "g1"


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda state: state.pop("tokens"), id="no tokens"),
        pytest.param(lambda state: state.update(extra=1), id="unknown key"),
        pytest.param(
            lambda state: state.update(clients=[]), id="clients not an object"
        ),
        pytest.param(
            lambda state: state["clients"]["c1"].pop("redirect_uris"),
            id="client without redirect uris",
        ),
        pytest.param(
            lambda state: state["clients"]["c1"].update(
                redirect_uris=["https://evil.example/cb"]
            ),
            id="client with another redirect uri",
        ),
        pytest.param(
            lambda state: state["clients"]["c1"].update(client_id="c2"),
            id="client under another id",
        ),
        pytest.param(
            lambda state: state["tokens"][TOKEN_HASH].pop("grant"),
            id="token without grant",
        ),
        pytest.param(
            lambda state: state["tokens"][TOKEN_HASH].update(kind="id"),
            id="unknown token kind",
        ),
        pytest.param(
            lambda state: state["tokens"][TOKEN_HASH].update(expires_at="soon"),
            id="expiry not a number",
        ),
        pytest.param(
            lambda state: state["tokens"][TOKEN_HASH].update(scopes="agents"),
            id="scopes not a list",
        ),
        pytest.param(
            lambda state: state["tokens"][TOKEN_HASH].update(scopes=["other"]),
            id="token without the scope",
        ),
        pytest.param(
            lambda state: state["tokens"][TOKEN_HASH].update(client_id="c2"),
            id="token for unknown client",
        ),
        pytest.param(
            lambda state: state["tokens"].update(plain=state["tokens"].pop(TOKEN_HASH)),
            id="key not a hash",
        ),
    ],
)
def test_a_malformed_state_file_stops_startup_with_the_fix(
    tmp_path: Path, change
) -> None:
    # Caught at startup rather than as a failed request later.
    (tmp_path / "oauth.json").write_text(json.dumps(state_file(change)))
    with pytest.raises(
        RuntimeError, match=r"oauth\.json .*Deleting it signs the connector out"
    ):
        GatewayOAuth(settings(tmp_path))


def test_a_state_file_error_shows_no_values(tmp_path: Path) -> None:
    def change(state: dict) -> None:
        state["clients"]["c1"].update(
            client_secret=CLIENT_SECRET, redirect_uris=CLIENT_SECRET
        )
        # A token written by hand where its hash belongs.
        state["tokens"][RAW_TOKEN] = state["tokens"].pop(TOKEN_HASH)

    (tmp_path / "oauth.json").write_text(json.dumps(state_file(change)))
    with pytest.raises(RuntimeError) as error:
        GatewayOAuth(settings(tmp_path))
    assert "clients.c1.redirect_uris" in str(error.value) and "tokens.<token>" in str(
        error.value
    )
    assert CLIENT_SECRET not in str(error.value) and RAW_TOKEN not in str(error.value)


def test_a_leftover_temporary_file_does_not_loosen_the_mode(
    client: TestClient, tmp_path: Path
) -> None:
    # Left by a crash, or made by hand with a looser mode.
    leftover = tmp_path / "oauth.json.tmp"
    leftover.write_text("{}")
    leftover.chmod(0o644)
    connect(client)
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / "oauth.json").stat().st_mode) == 0o600
    # On Windows too: opening the leftover with O_EXCL would fail every save.
    assert not leftover.exists()


@pytest.mark.skipif(os.name != "posix", reason="folders are synced on POSIX only")
def test_saving_syncs_the_file_before_the_rename_and_the_folder_after(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps = []
    fsync, replace = os.fsync, os.replace

    def recording_fsync(fd: int) -> None:
        steps.append(
            "sync folder" if stat.S_ISDIR(os.fstat(fd).st_mode) else "sync file"
        )
        fsync(fd)

    def recording_replace(source, destination) -> None:
        steps.append("rename")
        replace(source, destination)

    monkeypatch.setattr(os, "fsync", recording_fsync)
    monkeypatch.setattr(os, "replace", recording_replace)
    connect(client)
    assert steps == ["sync file", "rename", "sync folder"]


# A client as claude.ai registers it, for tests on TokenStore itself.
CLAUDE = OAuthClientInformationFull(
    client_id="c1", redirect_uris=[CALLBACK], token_endpoint_auth_method="none"
)


def logged(caplog: pytest.LogCaptureFixture, level: str, text: str) -> bool:
    return any(
        record.levelname == level and text in record.getMessage()
        for record in caplog.records
    )


def folder_sync_failing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every folder sync fails; files still sync."""
    fsync = os.fsync

    def failing_fsync(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EIO, "Input/output error")
        fsync(fd)

    monkeypatch.setattr(os, "fsync", failing_fsync)


def full_disk(*args) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def read_only(monkeypatch: pytest.MonkeyPatch) -> list:
    """Renaming and deleting oauth.json fail, as on a disk remounted read-only. Other files
    can still be deleted, so a save gets as far as the rename. Returns the renames tried."""
    renames, unlink = [], os.unlink

    def refuse(*args) -> None:
        renames.append(args)
        raise OSError(errno.EROFS, "Read-only file system")

    def unlink_all_but_the_state(path, *args, **kwargs) -> None:
        if Path(path).name == "oauth.json":
            raise OSError(errno.EROFS, "Read-only file system")
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "replace", refuse)
    monkeypatch.setattr(os, "unlink", unlink_all_but_the_state)
    return renames


def revoke(client: TestClient, client_id: str, token: str) -> httpx.Response:
    # The SDK's revocation form requires client_secret, even empty for a public client.
    return client.post(
        "/revoke", data={"token": token, "client_id": client_id, "client_secret": ""}
    )


@pytest.mark.skipif(os.name != "posix", reason="folders are synced on POSIX only")
def test_a_folder_that_wont_sync_still_hands_out_the_new_tokens(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # By then the new state is in place and the old refresh token gone: failing the request
    # would sign the client out. With no revocation at stake, it's only a warning.
    client_id, tokens = connect(client)
    folder_sync_failing(monkeypatch)
    with caplog.at_level("WARNING", logger="mcp_gateway.identity"):
        renewed = refresh(client, client_id, tokens["refresh_token"])
    assert renewed.status_code == 200, renewed.text
    assert list_tools(client, renewed.json()["access_token"]).status_code == 200
    assert logged(caplog, "WARNING", "couldn't sync its folder")
    assert not [record for record in caplog.records if record.levelname == "ERROR"]


@pytest.mark.parametrize("failing", ["fsync", "replace"])
def test_a_refresh_that_cant_be_saved_keeps_the_old_tokens(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    # The client never gets the new tokens; if the old ones were gone too, it would be
    # signed out until a restart read them back from the file.
    client_id, tokens = connect(client)
    saved = (tmp_path / "oauth.json").read_text()
    with monkeypatch.context() as patch:
        patch.setattr(os, failing, full_disk)
        with pytest.raises(OSError, match="No space left"):
            refresh(client, client_id, tokens["refresh_token"])
    assert (tmp_path / "oauth.json").read_text() == saved
    # Not left taking up space on a full disk.
    assert not (tmp_path / "oauth.json.tmp").exists()
    assert list_tools(client, tokens["access_token"]).status_code == 200
    renewed = refresh(client, client_id, tokens["refresh_token"])
    assert renewed.status_code == 200, renewed.text
    assert list_tools(client, renewed.json()["access_token"]).status_code == 200


@pytest.mark.parametrize(
    ("failing", "level", "message"),
    [
        # With every fsync failing, the deletion's folder sync fails too: said, not claimed safe.
        pytest.param(
            "fsync",
            "ERROR",
            "so deleted it, but couldn't sync its folder",
            marks=pytest.mark.skipif(
                os.name != "posix", reason="folders are synced on POSIX only"
            ),
        ),
        (
            "replace",
            "WARNING",
            "so deleted it: a restart before the next successful save signs every client out",
        ),
    ],
)
def test_a_revocation_that_cant_be_saved_still_revokes(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failing: str,
    level: str,
    message: str,
) -> None:
    # A token revoked because it leaked must stop working, whatever the disk does.
    client_id, tokens = connect(client)
    other_id, other = connect(client)
    with (
        monkeypatch.context() as patch,
        caplog.at_level("WARNING", logger="mcp_gateway.identity"),
    ):
        patch.setattr(os, failing, full_disk)
        with pytest.raises(OSError, match="No space left"):
            revoke(client, client_id, tokens["refresh_token"])
    assert logged(caplog, level, message)
    assert list_tools(client, tokens["access_token"]).status_code == 401
    assert (
        refresh(client, client_id, tokens["refresh_token"]).json()["error"]
        == "invalid_grant"
    )
    # The next save that succeeds writes the state down again, without the revoked grant.
    assert refresh(client, other_id, other["refresh_token"]).status_code == 200
    assert (
        hashlib.sha256(tokens["access_token"].encode()).hexdigest()
        not in (tmp_path / "oauth.json").read_text()
    )


def test_a_revocation_interrupted_while_saving_still_revokes(
    tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Not only disk errors: whatever stops the save, the revoked tokens stop working. (On the
    # store itself: an exception that isn't an Exception would stop the test client too.)
    class Interrupted(BaseException):
        pass

    def interrupted(*args) -> None:
        raise Interrupted

    store = TokenStore(tmp_path / "oauth.json", clock)
    tokens = store.issue(CLAUDE, ["agents"])
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupted)
        with pytest.raises(Interrupted):
            store.revoke(tokens.refresh_token)
    assert store.find(tokens.access_token, "access") is None
    assert not (tmp_path / "oauth.json").exists()


def test_a_revocation_that_cant_be_saved_survives_a_restart(
    make_client,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The file still lists the revoked tokens, so it goes: after a restart every client
    # signs in again, rather than the revoked tokens working again.
    client = make_client()
    client_id, tokens = connect(client)
    with (
        monkeypatch.context() as patch,
        caplog.at_level("WARNING", logger="mcp_gateway.identity"),
    ):
        patch.setattr(os, "replace", full_disk)
        with pytest.raises(OSError, match="No space left"):
            revoke(client, client_id, tokens["refresh_token"])
    assert not (tmp_path / "oauth.json").exists()
    assert logged(caplog, "WARNING", "signs every client out")
    restarted = make_client()
    assert list_tools(restarted, tokens["access_token"]).status_code == 401
    # The client went with the file.
    assert (
        refresh(restarted, client_id, tokens["refresh_token"]).json()["error"]
        == "invalid_client"
    )


def test_a_revocation_that_cant_be_saved_or_deleted_says_what_to_do(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client_id, tokens = connect(client)
    with (
        monkeypatch.context() as patch,
        caplog.at_level("ERROR", logger="mcp_gateway.identity"),
    ):
        renames = read_only(patch)
        with pytest.raises(OSError, match="Read-only"):
            revoke(client, client_id, tokens["refresh_token"])
    assert len(renames) == 1
    assert (tmp_path / "oauth.json").exists()
    # Stopping while the disk is read-only would lose the only copy of the revocation.
    assert logged(
        caplog,
        "ERROR",
        "Don't stop or restart mcp-gateway while the disk can't be written",
    )
    assert logged(
        caplog,
        "ERROR",
        "stop mcp-gateway, delete the file (every client signs in again) and start it",
    )
    assert list_tools(client, tokens["access_token"]).status_code == 401


@pytest.mark.skipif(os.name != "posix", reason="folders are synced on POSIX only")
def test_a_revocation_whose_folder_wont_sync_says_what_to_do(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The file is in place, so the revocation stands; but if the power goes before another
    # save is fully on disk, the old file comes back and every save after that keeps it.
    client_id, tokens = connect(client)
    with (
        monkeypatch.context() as patch,
        caplog.at_level("ERROR", logger="mcp_gateway.identity"),
    ):
        folder_sync_failing(patch)
        response = revoke(client, client_id, tokens["refresh_token"])
    assert response.status_code == 200
    assert logged(caplog, "ERROR", "Revoked a grant")
    assert logged(
        caplog,
        "ERROR",
        "every save after that keeps them: then stop mcp-gateway, delete",
    )
    assert list_tools(client, tokens["access_token"]).status_code == 401


@pytest.mark.skipif(os.name != "posix", reason="folders are synced on POSIX only")
def test_a_save_that_holds_the_only_record_of_a_revocation_is_an_error_until_one_is_on_disk(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client_id, tokens = connect(client)
    other_id, other = connect(client)
    # The revocation exists only in memory: neither saved nor deleted.
    with monkeypatch.context() as patch:
        read_only(patch)
        with pytest.raises(OSError, match="Read-only"):
            revoke(client, client_id, tokens["refresh_token"])
    # The next save is its only record, so a folder that won't sync is an error.
    with (
        monkeypatch.context() as patch,
        caplog.at_level("WARNING", logger="mcp_gateway.identity"),
    ):
        folder_sync_failing(patch)
        other = refresh(client, other_id, other["refresh_token"]).json()
    assert logged(caplog, "ERROR", "the only record of a revocation")
    # Once a save is fully on disk, the revocation is safe and a later one is a warning again.
    other = refresh(client, other_id, other["refresh_token"]).json()
    caplog.clear()
    with (
        monkeypatch.context() as patch,
        caplog.at_level("WARNING", logger="mcp_gateway.identity"),
    ):
        folder_sync_failing(patch)
        refresh(client, other_id, other["refresh_token"])
    assert logged(caplog, "WARNING", "couldn't sync its folder")
    assert not logged(caplog, "ERROR", "the only record of a revocation")


@pytest.mark.skipif(os.name != "posix", reason="folders are synced on POSIX only")
def test_a_revocation_at_risk_stays_at_risk_across_a_restart(
    make_client, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # The restarted process reads the renamed file from the page cache, but it may not be
    # on disk: while the folder still won't sync, saves that aren't on disk stay errors.
    client = make_client()
    client_id, tokens = connect(client)
    other_id, other = connect(client)
    with (
        monkeypatch.context() as patch,
        caplog.at_level("WARNING", logger="mcp_gateway.identity"),
    ):
        folder_sync_failing(patch)
        assert revoke(client, client_id, tokens["refresh_token"]).status_code == 200
        restarted = make_client()
        caplog.clear()
        other = refresh(restarted, other_id, other["refresh_token"]).json()
    assert logged(caplog, "ERROR", "the only record of a revocation")
    # A restart whose folder syncs puts everything on disk: nothing is at risk any more.
    caplog.clear()
    restarted_again = make_client()
    with (
        monkeypatch.context() as patch,
        caplog.at_level("WARNING", logger="mcp_gateway.identity"),
    ):
        folder_sync_failing(patch)
        refresh(restarted_again, other_id, other["refresh_token"])
    assert logged(caplog, "WARNING", "couldn't sync its folder")
    assert not logged(caplog, "ERROR", "the only record of a revocation")


@pytest.mark.skipif(os.name != "posix", reason="folders are synced on POSIX only")
def test_a_revocation_is_at_risk_until_one_is_fully_on_disk(
    tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = TokenStore(tmp_path / "oauth.json", clock)
    grants = [store.issue(CLAUDE, ["agents"]) for _ in range(4)]
    # Revoked, but the folder won't sync: a power cut could undo it.
    with monkeypatch.context() as patch:
        folder_sync_failing(patch)
        store.revoke(grants[0].refresh_token)
    assert store.revocation_at_risk
    # A revocation fully on disk records the earlier one too.
    store.revoke(grants[1].refresh_token)
    assert not store.revocation_at_risk
    with monkeypatch.context() as patch:
        folder_sync_failing(patch)
        store.revoke(grants[2].refresh_token)
    assert store.revocation_at_risk
    # So does deleting the file, once that is on disk: a restart then has no tokens at all.
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", full_disk)
        with pytest.raises(OSError, match="No space left"):
            store.revoke(grants[3].refresh_token)
    assert not store.revocation_at_risk


def test_a_sign_in_that_cant_be_saved_changes_nothing(
    tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = TokenStore(tmp_path / "oauth.json", clock)
    store.issue(CLAUDE, ["agents"])
    tokens, clients = dict(store.tokens), dict(store.clients)
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", full_disk)
        with pytest.raises(OSError, match="No space left"):
            store.issue(CLAUDE, ["agents"])
    assert (store.tokens, store.clients) == (tokens, clients)


HOLD_STATE = """
import sys
from pathlib import Path
from mcp_gateway.infra.settings import Settings
from mcp_gateway.identity import GatewayOAuth
GatewayOAuth(Settings(oauth_passphrase="p" * 16, state_dir=Path(sys.argv[1]),
                      public_host="host"))
print("started", flush=True)
sys.stdin.read()
"""


def hold_state(state_dir: Path) -> subprocess.Popen:
    """Another process with a gateway on `state_dir`; it ends when its stdin closes."""
    return subprocess.Popen(
        [sys.executable, "-c", HOLD_STATE, str(state_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def started(holder: subprocess.Popen) -> bool:
    """Whether the other process got the state, waiting at most 30 s rather than forever."""
    ready, _, _ = select.select([holder.stdout], [], [], 30)
    return bool(ready) and holder.stdout.readline() == "started\n"


def end(holder: subprocess.Popen) -> None:
    try:
        holder.communicate("", timeout=30)
    except subprocess.TimeoutExpired:
        holder.kill()
        holder.communicate()


@pytest.mark.skipif(os.name != "posix", reason="no lock without fcntl")
def test_a_second_process_cannot_use_the_same_state(tmp_path: Path) -> None:
    # oauth.json is read once and sign-ins and wrong-passphrase counts live in one process's
    # memory: a second (uvicorn --workers, another instance) would refuse the first one's
    # tokens, overwrite them, lose sign-ins and multiply guesses.
    holder = hold_state(tmp_path)
    try:
        assert started(holder)
        with pytest.raises(RuntimeError, match="Another mcp-gateway process"):
            GatewayOAuth(settings(tmp_path))
    finally:
        end(holder)
    # Once it has exited, the state is free again.
    assert_state_is_free(tmp_path)


def assert_state_is_free(state_dir: Path) -> None:
    holder = hold_state(state_dir)
    try:
        assert started(holder)
    finally:
        end(holder)


@pytest.mark.skipif(os.name != "posix", reason="no lock without fcntl")
def test_the_state_is_unlocked_at_shutdown(tmp_path: Path, clock: Clock) -> None:
    with TestClient(
        create_app(
            settings(tmp_path), oauth=GatewayOAuth(settings(tmp_path), clock=clock)
        )
    ):
        pass
    assert_state_is_free(tmp_path)


@pytest.mark.skipif(os.name != "posix", reason="no lock without fcntl")
def test_the_state_is_unlocked_when_it_cant_be_read(tmp_path: Path) -> None:
    (tmp_path / "oauth.json").write_text("{not json")
    with pytest.raises(RuntimeError):
        GatewayOAuth(settings(tmp_path))
    (tmp_path / "oauth.json").unlink()
    assert_state_is_free(tmp_path)


@pytest.mark.skipif(os.name != "posix", reason="no lock without fcntl")
def test_the_state_is_unlocked_when_the_start_fails_after_locking_it(
    tmp_path: Path,
) -> None:
    # webhook.json is read after the state folder is locked; its lock file can't be opened.
    (tmp_path / "webhook.lock").mkdir()
    with pytest.raises(IsADirectoryError):
        create_app(settings(tmp_path))
    (tmp_path / "webhook.lock").rmdir()
    assert_state_is_free(tmp_path)


@pytest.mark.skipif(os.name != "posix", reason="no lock without fcntl")
def test_a_lock_that_fails_otherwise_is_not_blamed_on_another_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_locks(fd: int, operation: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr("mcp_gateway.infra.state_lock.fcntl.lockf", no_locks)
    with pytest.raises(
        StartupError, match=r"Can't lock .*oauth\.lock .*No locks available"
    ):
        GatewayOAuth(settings(tmp_path))


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0,
    reason="needs file modes that bind the owner",
)
def test_a_lock_file_the_gateway_cant_open_says_whose_it_must_be(
    tmp_path: Path,
) -> None:
    # As after starting the gateway by hand as root: the service's user can't open it.
    (tmp_path / "oauth.lock").touch(mode=0o400)
    with pytest.raises(
        StartupError, match="must belong to the user mcp-gateway runs as"
    ):
        GatewayOAuth(settings(tmp_path))


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0,
    reason="needs file modes that bind the owner",
)
def test_a_state_file_the_gateway_cant_read_is_not_to_be_deleted(
    tmp_path: Path,
) -> None:
    # Deleting it would sign the connector out; the fix is who owns it.
    (tmp_path / "oauth.json").write_text(json.dumps(state_file()))
    (tmp_path / "oauth.json").chmod(0)
    with pytest.raises(
        StartupError, match="must belong to the user mcp-gateway runs as"
    ) as error:
        GatewayOAuth(settings(tmp_path))
    assert "Deleting" not in str(error.value)


def test_a_state_dir_that_cant_be_made_says_so(tmp_path: Path) -> None:
    (tmp_path / "file").touch()
    with pytest.raises(
        StartupError, match="MCP_GATEWAY_STATE_DIR must be a writable folder"
    ):
        GatewayOAuth(settings(tmp_path / "file" / "state"))
