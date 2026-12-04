"""MCP server exposed to claude.ai as a custom connector: the composition root.

Layout: mcp/ (the MCP tools, their instructions and the call pipeline) → operations/
(what each tool does, and its speakable reply in operations/speech.py) → fleet/ (which
agent host an id names) → bridge/ (agent-bridge client and its typed answers);
state/registry.py keeps the hosts in bridges.json, cli.py changes it, and lan/ lets
bridges on the LAN add themselves and a LAN service register for events/, which tells it
about tool calls (through mcp/'s CallEvents middleware). identity/ signs the connector in
and keeps its tokens. edge/ stands in front of it all: it lets only the LAN reach lan/ and
only loopback (the tunnel) the rest, checks the tokens and guards the MCP endpoint.
infra/ holds what they all build on: state files, the state folder's lock, secret
hashing, LAN address rules, settings, logging, invalid input in words. This module builds
them from the settings, stacks them and starts and stops them; server.py is uvicorn's
entry point.
"""

import asyncio
import logging
from collections.abc import Callable

from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mcp_gateway.bridge import AgentBridge, BridgeError
from mcp_gateway.edge import ALLOWED_ORIGINS, BearerAuth, McpGuard, ZoneGate
from mcp_gateway.events import Deliverer, WebhookState
from mcp_gateway.fleet import Fleet
from mcp_gateway.identity import GatewayOAuth
from mcp_gateway.infra.settings import Settings, StartupError
from mcp_gateway.lan.enrollment import Enrollment, enrollment_routes
from mcp_gateway.lan.router import LanRouter
from mcp_gateway.lan.webhook import webhook_routes
from mcp_gateway.mcp import build_server, instructions
from mcp_gateway.state.registry import Registry, RegistryError

log = logging.getLogger(__name__)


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
        McpGuard(
            Lifespan(transport, fleet, oauth, deliverer, check_hosts), fleet.refresh
        ),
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


class Lifespan:
    """Startup and shutdown, around the transport's own lifespan:

    - at startup the agent hosts are brought up to date with bridges.json, which
      `mcp-gateway bridges` may have changed;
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
