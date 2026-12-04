"""MCP server exposed to claude.ai as a custom connector.

Layout: mcp/ (the MCP tools, their instructions and the call pipeline) → operations/
(what each tool does, and its speakable reply in operations/speech.py) → fleet/ (which
agent host an id names) → bridge/ (agent-bridge client and its typed answers);
state/registry.py keeps the hosts in bridges.json, cli.py changes it, and lan/ lets
bridges on the LAN add themselves and a LAN service register for events/, which tells it
about tool calls (through mcp/'s CallEvents middleware). edge/zones.py lets only the LAN
reach lan/ and only loopback (the tunnel) the rest. identity/ signs the connector in and
keeps its tokens; auth.py checks them in front of the MCP endpoint. infra/ holds what
they all build on: state files, the state folder's lock, secret hashing, LAN address
rules, settings, logging, invalid input in words.
"""

import asyncio
import logging
import sys
from collections.abc import Callable

from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from uvicorn.config import STARTUP_FAILURE

from mcp_gateway.auth import BearerAuth
from mcp_gateway.bridge import AgentBridge, BridgeError
from mcp_gateway.edge.zones import ZoneGate
from mcp_gateway.events import Deliverer, WebhookState
from mcp_gateway.fleet import Fleet
from mcp_gateway.identity import GatewayOAuth
from mcp_gateway.infra.logging import configure_logging
from mcp_gateway.infra.settings import Settings, StartupError
from mcp_gateway.lan.enrollment import Enrollment, enrollment_routes
from mcp_gateway.lan.router import LanRouter
from mcp_gateway.lan.webhook import webhook_routes
from mcp_gateway.mcp import build_server, instructions
from mcp_gateway.state.registry import Registry, RegistryError

log = logging.getLogger(__name__)

# claude.ai calls the connector from Anthropic's servers and may send no Origin at all
# (accepted); Anthropic also serves Claude from claude.com.
ALLOWED_ORIGINS = ("https://claude.ai", "https://claude.com")


def create_app(
    settings: Settings,
    connect: Callable[[str, str], AgentBridge] = AgentBridge.connect,
    oauth: GatewayOAuth | None = None,
    enrollment: Enrollment | None = None,
    check_hosts: bool = True,
    deliverer: Deliverer | None = None,
) -> ASGIApp:
    """`connect` makes the client for a bridge's URL and token; `check_hosts` asks every
    host about itself at startup."""
    oauth = oauth or GatewayOAuth(settings)
    try:
        registry = Registry(settings.state_dir / "bridges.json")
    except RegistryError as error:
        oauth.close()
        raise StartupError(str(error)) from None
    fleet = Fleet(registry, connect)
    deliverer = deliverer or Deliverer(
        WebhookState(settings.state_dir / "webhook.json")
    )
    mcp = build_server(fleet, oauth, deliverer)
    # The instructions name the hosts, so they follow the registry.
    fleet.on_change = lambda names: setattr(
        mcp._lowlevel_server, "instructions", instructions(names)
    )
    fleet.on_change(registry.names())
    transport = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[settings.public_host, "127.0.0.1:*", "localhost:*"],
            allowed_origins=list(ALLOWED_ORIGINS),
        ),
    )
    app = BearerAuth(
        StatelessEdges(transport, fleet, oauth, deliverer, check_hosts),
        oauth.load_access_token,
        oauth.resource_metadata_url,
    )
    # In front of the token check: bridges have no OAuth token, and the routes check their own.
    enrollment = enrollment or Enrollment(settings.state_dir / "enrollment.json")

    async def tool_names() -> set[str]:
        return {tool.name for tool in await mcp.list_tools()}

    lan = LanRouter(
        [
            *enrollment_routes(registry, enrollment, connect),
            *webhook_routes(deliverer.state, deliverer, tool_names),
        ]
    )
    return ZoneGate(app, lan)


class StatelessEdges:
    """The parts of the transport the SDK leaves to the server, behind the token check:

    - a refused Origin is logged as an error: the request had a valid token, so it most
      likely came from the Claude app, and every call will fail the same way;
    - GET /mcp answers 405, as the spec allows: stateless mode never sends anything on a GET
      stream, which would only hold a task open until the client hangs up;
    - at startup and before every MCP request the agent hosts are brought up to date with
      bridges.json, which `mcp-gateway bridges` may have changed;
    - at startup every host is asked about itself in the background, so an upgrade on
      either side shows in bridges.json without waiting for a tool call;
    - on shutdown the agent-bridge and webhook clients are closed and the state folder
      unlocked.
    """

    def __init__(
        self,
        app: ASGIApp,
        fleet: Fleet,
        oauth: GatewayOAuth,
        deliverer: Deliverer,
        check_hosts: bool = True,
    ):
        self.app = app
        self.fleet = fleet
        self.oauth = oauth
        self.deliverer = deliverer
        self.check_hosts = check_hosts
        self._checking: asyncio.Task | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(
                scope,
                self._refreshing_hosts_on_startup(receive),
                self._closing_hosts_on_shutdown(send),
            )
            return
        if scope["type"] == "http" and scope["path"] == "/mcp":
            origin = Headers(scope=scope).get("origin")
            if origin and origin not in ALLOWED_ORIGINS:
                log.error(
                    "403 %s %s: Origin %r is not allowed (allowed: %s); the token was valid, "
                    "so if this is the Claude app, every call fails until the Origin is allowed",
                    scope["method"],
                    scope["path"],
                    origin,
                    ", ".join(ALLOWED_ORIGINS),
                )
                await JSONResponse({"error": "origin not allowed"}, status_code=403)(
                    scope, receive, send
                )
                return
            if scope["method"] == "GET":
                response = JSONResponse(
                    {"error": "method not allowed"},
                    status_code=405,
                    headers={"Allow": "POST"},
                )
                await response(scope, receive, send)
                return
            await self.fleet.refresh()
        await self.app(scope, receive, send)

    def _refreshing_hosts_on_startup(self, receive: Receive) -> Receive:
        async def wrapped() -> Message:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await self.fleet.refresh()
                if self.check_hosts:
                    # Not awaited: a sleeping host would hold up /mcp.
                    self._checking = asyncio.create_task(self._checking_hosts())
            return message

        return wrapped

    async def _checking_hosts(self) -> None:
        try:
            for host, answer in await self.fleet.ask_all():
                if isinstance(answer, BridgeError):
                    log.warning(
                        "%s didn't answer at the gateway's start (%s).",
                        host.name,
                        answer,
                    )
        except Exception:
            log.exception("Couldn't ask the agent hosts about themselves at startup")

    def _closing_hosts_on_shutdown(self, send: Send) -> Send:
        async def wrapped(message: Message) -> None:
            if message["type"] == "lifespan.shutdown.complete":
                if self._checking is not None:
                    self._checking.cancel()
                    await asyncio.gather(self._checking, return_exceptions=True)
                await self.fleet.aclose()
                await self.deliverer.aclose()
                self.oauth.close()
            await send(message)

        return wrapped


def main() -> ASGIApp:
    """uvicorn factory: `uvicorn mcp_gateway.server:main --factory`."""
    configure_logging()
    try:
        return create_app(Settings.from_env())
    except StartupError as error:
        # Bad settings or state, or another process on the state folder: the message is enough.
        log.error("%s", error)
    except Exception:
        log.exception("mcp-gateway could not start")
    # With --workers, uvicorn stops on this exit code instead of starting the worker again and again.
    sys.exit(STARTUP_FAILURE)
