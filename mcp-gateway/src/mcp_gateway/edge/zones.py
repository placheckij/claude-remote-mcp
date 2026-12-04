"""The zone gate: which callers may reach which routes on the one listener.

The LAN routes (lan/) share the listener with /mcp but serve the LAN only: the tunnel
doesn't publish them, and they answer 404 to anything it forwarded or that comes from
elsewhere. Everything else answers 404 to all but loopback, where cloudflared calls from.
"""

import logging

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from mcp_gateway.infra.network import is_lan, is_loopback
from mcp_gateway.lan.router import LanRouter, peer

log = logging.getLogger(__name__)

# Cloudflare adds both to every request the tunnel forwards.
TUNNEL_HEADERS = (b"cf-connecting-ip", b"cf-ray")


class ZoneGate:
    """`app` for loopback, with `lan` in front of it for the LAN paths."""

    def __init__(self, app: ASGIApp, lan: LanRouter):
        self.app = app
        self.lan = lan
        self._told = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Only these paths: a Router would also take the lifespan events, which `app` needs.
        if scope["type"] == "http" and self.lan.serves(scope["path"]):
            # Before routing: the Router's 405 for a wrong method, or plain-text 404 for a
            # wrong path, would tell outsiders which routes exist.
            if (reason := _outside(Request(scope))) is not None:
                log.warning("404 %s %s: %s.", scope["method"], scope["path"], reason)
                await JSONResponse({"error": "not found"}, status_code=404)(
                    scope, receive, send
                )
            else:
                await self.lan(scope, receive, send)
        elif scope["type"] != "lifespan" and not _is_loopback(scope):
            # The rest is for the tunnel, whose cloudflared calls from this host: from the
            # LAN it would get past the tunnel's path rules.
            if not self._told and _forwarded_from_outside(scope):
                self._told = True
                log.error(
                    "Refusing what the tunnel forwards: uvicorn gave its caller as %s, from X-Forwarded-For, "
                    "instead of 127.0.0.1. Start it with --no-proxy-headers.",
                    scope["client"][0],
                )
            await JSONResponse({"error": "not found"}, status_code=404)(
                scope, receive, send
            )
        else:
            await self.app(scope, receive, send)


def _outside(request: Request) -> str | None:
    """Why a caller may not use the LAN routes, or None if it may."""
    if any(name in TUNNEL_HEADERS for name, _ in request.scope["headers"]):
        return "forwarded by the tunnel"
    if not is_lan(peer(request)):
        return f"{peer(request)} isn't on the LAN"
    return None


def _forwarded_from_outside(scope: Scope) -> bool:
    """A tunnel request whose caller isn't on the LAN: only uvicorn's proxy headers make
    one, by taking the caller from X-Forwarded-For."""
    client = scope.get("client")
    if not client:
        return False
    return not is_lan(client[0]) and any(
        name in TUNNEL_HEADERS for name, _ in scope["headers"]
    )


def _is_loopback(scope: Scope) -> bool:
    client = scope.get("client")
    if not client:
        return False
    return is_loopback(client[0])
