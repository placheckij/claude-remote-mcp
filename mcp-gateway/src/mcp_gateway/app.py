"""MCP server exposed to claude.ai as a custom connector: the composition root.

Layout: mcp/ (the MCP tools, their instructions and the call pipeline) → operations/
(what each tool does, and its speakable reply in operations/speech.py) → fleet/ (which
agent host an id names) → bridge/ (agent-bridge client and its typed answers);
state/registry.py keeps the hosts in bridges.json, cli/ changes it, enrollment/ lets
bridges add themselves to it, and lan/ serves that to bridges on the LAN and lets a LAN
service register for events/, which tells it about tool calls (through mcp/'s CallEvents
middleware). identity/ signs the connector in and keeps its tokens. edge/ stands in front
of it all: it lets only the LAN reach lan/ and only loopback (the tunnel) the rest, checks
the tokens and guards the MCP endpoint.
infra/ holds what they all build on: state files, the state folder's lock, secret
hashing, LAN address rules, settings, logging, invalid input in words. This module builds
them from the settings, stacks them and starts and stops them; server.py is uvicorn's
entry point.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.types import ASGIApp

from mcp_gateway.bridge import AgentBridge, BridgeError
from mcp_gateway.edge import ALLOWED_ORIGINS, BearerAuth, McpGuard, ZoneGate
from mcp_gateway.enrollment.self_service import SelfService
from mcp_gateway.enrollment.window import Enrollment
from mcp_gateway.events import Deliverer, WebhookState
from mcp_gateway.fleet import Fleet
from mcp_gateway.identity import GatewayOAuth
from mcp_gateway.infra.settings import Settings, StartupError
from mcp_gateway.lan.enrollment import enrollment_routes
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
    # From here the state folder is locked: a start that fails unlocks it again. The
    # clients made before that have opened no connection, so they hold nothing.
    try:
        return _build(settings, connect, oauth, enrollment, check_hosts, deliverer)
    except RegistryError as error:
        oauth.close()
        raise StartupError(str(error)) from None
    except BaseException:
        oauth.close()
        raise


def _build(
    settings: Settings,
    connect: Callable[[str, str], AgentBridge],
    oauth: GatewayOAuth,
    enrollment: Enrollment | None,
    check_hosts: bool,
    deliverer: Deliverer | None,
) -> ASGIApp:
    registry = Registry(settings.state_dir / "bridges.json")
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
    _start_and_stop(transport, fleet, oauth, deliverer, check_hosts)
    app = BearerAuth(
        McpGuard(transport, fleet.refresh),
        oauth.load_access_token,
        oauth.resource_metadata_url,
    )
    # In front of the token check: bridges have no OAuth token, and the routes check their own.
    enrollment = enrollment or Enrollment(settings.state_dir / "enrollment.json")

    async def tool_names() -> set[str]:
        return {tool.name for tool in await mcp.list_tools()}

    lan = LanRouter(
        [
            *enrollment_routes(SelfService(registry, enrollment, connect)),
            *webhook_routes(deliverer.state, deliverer, tool_names),
        ]
    )
    return ZoneGate(app, lan)


def _start_and_stop(
    transport: Starlette,
    fleet: Fleet,
    oauth: GatewayOAuth,
    deliverer: Deliverer,
    check_hosts: bool,
) -> None:
    """Startup and shutdown, around the transport's own lifespan (its session manager):

    - at startup the agent hosts are brought up to date with bridges.json, which
      `mcp-gateway bridges` may have changed;
    - at startup every host is asked about itself in the background, so an upgrade on
      either side shows in bridges.json without waiting for a tool call;
    - on shutdown, or a startup or shutdown that failed, the agent-bridge and webhook
      clients are closed and the state folder unlocked.
    """
    transport_lifespan = transport.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[Any]:
        checking: asyncio.Task | None = None
        try:
            await fleet.refresh()
            if check_hosts:
                # Not awaited: a sleeping host would hold up /mcp.
                checking = asyncio.create_task(_check_hosts(fleet))
            async with transport_lifespan(app) as state:
                yield state
        finally:
            if checking is not None:
                checking.cancel()
                await asyncio.gather(checking, return_exceptions=True)
            await fleet.aclose()
            await deliverer.aclose()
            oauth.close()

    transport.router.lifespan_context = lifespan


async def _check_hosts(fleet: Fleet) -> None:
    try:
        for host, answer in await fleet.ask_all():
            if isinstance(answer, BridgeError):
                log.warning(
                    "%s didn't answer at the gateway's start (%s).",
                    host.name,
                    answer,
                )
    except Exception:
        log.exception("Couldn't ask the agent hosts about themselves at startup")
