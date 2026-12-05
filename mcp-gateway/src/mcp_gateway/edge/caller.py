"""Who is calling, worked out once per request by the zone gate and kept in the ASGI scope
for the routes behind it: sign-in's lockout and the LAN routes' throttles read it there."""

from dataclasses import dataclass
from enum import Enum

from starlette.datastructures import Headers
from starlette.types import Scope

from mcp_gateway.infra import network

# Cloudflare adds both to every request the tunnel forwards.
TUNNEL_HEADERS = (b"cf-connecting-ip", b"cf-ray")

_SCOPE_KEY = "mcp_gateway.caller"


class Zone(Enum):
    """Where the peer is."""

    LOOPBACK = "loopback"
    LAN = "lan"
    OUTSIDE = "outside"


@dataclass(frozen=True)
class Caller:
    """`peer` is the address the connection comes from, IPv4-mapped ones as IPv4, "?" if
    there is none. `tunnel`: the request carries Cloudflare's tunnel headers. `source` is
    where the request comes from:

    - behind the tunnel the peer is the local cloudflared, and the source is the address
      Cloudflare saw, from CF-Connecting-IP (Cloudflare sets it; a client can't forge it
      through the tunnel);
    - behind another reverse proxy on this host it is the last X-Forwarded-For entry, the
      one the proxy added;
    - from any other peer the headers are ignored, and it is the peer. So is a header value
      that isn't an address, which would otherwise be a fresh throttle key per guess.
    """

    peer: str
    zone: Zone
    tunnel: bool
    source: str

    @classmethod
    def of(cls, scope: Scope) -> "Caller":
        """Worked out from the scope; `in_scope` gives the one the zone gate kept."""
        client = scope.get("client")
        raw = client[0] if client else "?"
        peer = network.address(raw) or raw
        if network.is_loopback(peer):
            zone = Zone.LOOPBACK
        elif network.is_lan(peer):
            zone = Zone.LAN
        else:
            zone = Zone.OUTSIDE
        headers = Headers(scope=scope)
        source = peer
        if zone is Zone.LOOPBACK:
            forwarded = headers.get("x-forwarded-for", "").rsplit(",", 1)[-1].strip()
            claimed = headers.get("cf-connecting-ip") or forwarded
            source = network.address(claimed) or peer
        tunnel = any(name in TUNNEL_HEADERS for name, _ in scope["headers"])
        return cls(peer, zone, tunnel, source)

    def keep(self, scope: Scope) -> None:
        scope[_SCOPE_KEY] = self

    @staticmethod
    def in_scope(scope: Scope) -> "Caller":
        """The caller the zone gate kept; a KeyError for a request that didn't pass it."""
        return scope[_SCOPE_KEY]
