"""The zone gate: which callers may reach which routes on the one listener.

The LAN routes (lan/) share the listener with /mcp but serve the LAN only: the tunnel
doesn't publish them, and they answer 404 to anything it forwarded or that comes from
elsewhere. Everything else answers 404 to all but loopback, where cloudflared calls from.
"""

import logging
from typing import Protocol

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from mcp_gateway.edge.caller import Caller, Zone

log = logging.getLogger(__name__)


class LanRoutes(Protocol):
    """The LAN routes (lan/router.py's LanRouter)."""

    def serves(self, path: str) -> bool: ...

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None: ...


class ZoneGate:
    """`app` for loopback, with `lan` in front of it for the LAN paths."""

    def __init__(self, app: ASGIApp, lan: LanRoutes):
        self.app = app
        self.lan = lan
        self._told = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        caller = Caller.of(scope)
        caller.keep(scope)
        # Only these paths: a Router would also take the lifespan events, which `app` needs.
        if scope["type"] == "http" and self.lan.serves(scope["path"]):
            # Before routing: the Router's 405 for a wrong method, or plain-text 404 for a
            # wrong path, would tell outsiders which routes exist.
            if (reason := _outside(caller)) is not None:
                log.warning("404 %s %s: %s.", scope["method"], scope["path"], reason)
                await _not_found(scope, receive, send)
            else:
                await self.lan(scope, receive, send)
        elif caller.zone is not Zone.LOOPBACK:
            # The rest is for the tunnel, whose cloudflared calls from this host: from the
            # LAN it would get past the tunnel's path rules.
            if not self._told and _forwarded_from_outside(scope, caller):
                self._told = True
                log.error(
                    "Refusing what the tunnel forwards: uvicorn gave its caller as %s, from X-Forwarded-For, "
                    "instead of 127.0.0.1. Start it with --no-proxy-headers.",
                    caller.peer,
                )
            await _not_found(scope, receive, send)
        else:
            await self.app(scope, receive, send)


async def _not_found(scope: Scope, receive: Receive, send: Send) -> None:
    await JSONResponse({"error": "not found"}, status_code=404)(scope, receive, send)


def _outside(caller: Caller) -> str | None:
    """Why a caller may not use the LAN routes, or None if it may."""
    if caller.tunnel:
        return "forwarded by the tunnel"
    if caller.zone is Zone.OUTSIDE:
        return f"{caller.peer} isn't on the LAN"
    return None


def _forwarded_from_outside(scope: Scope, caller: Caller) -> bool:
    """A tunnel request whose caller isn't on the LAN: only uvicorn's proxy headers make
    one, by taking the caller from X-Forwarded-For."""
    return bool(scope.get("client")) and caller.tunnel and caller.zone is Zone.OUTSIDE
