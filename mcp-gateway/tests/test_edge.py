"""Who is calling (edge/caller.py): the zone of the peer, whether the tunnel forwarded the
request, and the source address the throttles count. And what setup.sh puts in front of
the gateway: the paths the tunnel publishes and how uvicorn reports the caller."""

import re
from pathlib import Path
from typing import Any

import pytest

import mcp_gateway
from mcp_gateway.app import create_app
from mcp_gateway.edge import ZoneGate
from mcp_gateway.edge.caller import Caller, Zone
from mcp_gateway.identity import GatewayOAuth
from mcp_gateway.infra.settings import Settings


def caller(peer: str | None, **headers: str) -> Caller:
    scope = {
        "type": "http",
        "headers": [
            (name.replace("_", "-").lower().encode(), value.encode())
            for name, value in headers.items()
        ],
        "client": (peer, 50000) if peer is not None else None,
    }
    return Caller.of(scope)


@pytest.mark.parametrize(
    ("peer", "zone"),
    [
        ("127.0.0.1", Zone.LOOPBACK),
        ("::1", Zone.LOOPBACK),
        # A dual-stack socket gives IPv4 callers this way; Python 3.11's ipaddress doesn't
        # call this one loopback.
        ("::ffff:127.0.0.1", Zone.LOOPBACK),
        ("192.168.1.50", Zone.LAN),
        ("::ffff:192.168.1.50", Zone.LAN),
        ("fe80::1", Zone.LAN),
        ("8.8.8.8", Zone.OUTSIDE),
        ("not-an-address", Zone.OUTSIDE),
        (None, Zone.OUTSIDE),
    ],
)
def test_the_zone_is_the_peers(peer: str | None, zone: Zone) -> None:
    assert caller(peer).zone is zone


def test_an_ipv4_mapped_peer_counts_as_its_ipv4_address() -> None:
    assert caller("::ffff:192.168.1.50").peer == "192.168.1.50"
    assert caller(None).peer == "?"


@pytest.mark.parametrize("header", ["CF_Connecting_IP", "CF_Ray"])
def test_either_cloudflare_header_marks_the_tunnel(header: str) -> None:
    assert caller("127.0.0.1", **{header: "1.2.3.4"}).tunnel
    assert not caller("127.0.0.1").tunnel


@pytest.mark.parametrize("peer", ["127.0.0.1", "::ffff:127.0.0.1", "::1"])
def test_behind_the_tunnel_the_source_is_the_address_cloudflare_saw(peer: str) -> None:
    assert caller(peer, CF_Connecting_IP="203.0.113.7").source == "203.0.113.7"


@pytest.mark.parametrize("peer", ["192.168.1.50", "8.8.8.8"])
def test_the_address_headers_count_only_from_loopback(peer: str) -> None:
    # Without cloudflared or a proxy in front, anyone could set them to a fresh value.
    assert caller(peer, CF_Connecting_IP="203.0.113.7").source == peer
    assert caller(peer, X_Forwarded_For="203.0.113.8").source == peer


def test_behind_another_proxy_the_source_is_the_address_it_added() -> None:
    # nginx or Caddy on this host: the client may send its own X-Forwarded-For, which the
    # proxy appends to.
    forwarded = caller("127.0.0.1", X_Forwarded_For="10.9.9.9, 203.0.113.8")
    assert forwarded.source == "203.0.113.8"


@pytest.mark.parametrize(
    "headers",
    [
        {"CF_Connecting_IP": "guess-1"},
        {"X_Forwarded_For": "guess-1"},
        {"CF_Connecting_IP": "guess-1", "X_Forwarded_For": "203.0.113.8"},
    ],
)
def test_a_header_value_that_isnt_an_address_counts_as_the_peer(
    headers: dict[str, str],
) -> None:
    # Else it would be a fresh throttle key per guess.
    assert caller("127.0.0.1", **headers).source == "127.0.0.1"


def test_a_forwarded_ipv4_mapped_address_counts_as_its_ipv4_address() -> None:
    assert caller("::1", CF_Connecting_IP="::ffff:203.0.113.7").source == "203.0.113.7"


# setup.sh is what puts the gateway behind the tunnel; these hold it to the routes.
SETUP_SCRIPT = Path(mcp_gateway.__file__).parent / "deploy" / "setup.sh"
# Served to loopback but not published: for checks on this host.
LOCAL_ONLY = {"/healthz"}


def routes(tmp_path: Path) -> tuple[list[str], list[str]]:
    """The paths the gateway serves to loopback (the tunnel) and to the LAN, with a
    parameter filled in."""
    settings = Settings(
        oauth_passphrase="correct horse battery staple",
        state_dir=tmp_path,
        public_host="mcp.example.com",
    )
    oauth = GatewayOAuth(settings)
    try:
        gate = create_app(settings, oauth=oauth, check_hosts=False)
    finally:
        oauth.close()
    assert isinstance(gate, ZoneGate)
    behind: Any = gate.app
    # BearerAuth and McpGuard each keep the app behind them as `app`.
    while not hasattr(behind, "routes"):
        behind = behind.app

    def paths(table: list) -> list[str]:
        return [re.sub(r"\{\w+\}", "x", route.path) for route in table]

    lan: Any = gate.lan
    return paths(behind.routes), paths(lan.routes)


def ingress_path() -> re.Pattern[str]:
    match = re.search(r"^INGRESS_PATH='(.+)'$", SETUP_SCRIPT.read_text(), re.MULTILINE)
    assert match, "setup.sh no longer sets INGRESS_PATH"
    return re.compile(match.group(1))


def test_the_tunnel_publishes_exactly_the_routes_for_it(tmp_path: Path) -> None:
    # A route left out breaks the connector; a LAN route let in reaches the internet,
    # where only the zone gate's 404 would stop it.
    tunnel, lan = routes(tmp_path)
    published = ingress_path()
    assert "/mcp" in tunnel and "/enroll" in lan
    assert [p for p in tunnel if p not in LOCAL_ONLY and not published.match(p)] == []
    assert [p for p in [*lan, *LOCAL_ONLY] if published.match(p)] == []


def test_the_service_keeps_the_tunnels_caller_as_loopback() -> None:
    # With proxy headers uvicorn takes the caller from X-Forwarded-For, and the zone gate
    # then refuses all the tunnel forwards.
    (start,) = [
        line
        for line in SETUP_SCRIPT.read_text().splitlines()
        if line.startswith("ExecStart=") and "uvicorn" in line
    ]
    assert "--no-proxy-headers" in start.split()
