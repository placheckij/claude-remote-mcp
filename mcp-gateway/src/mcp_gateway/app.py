"""MCP server exposed to claude.ai as a custom connector: the composition root.

Layout: mcp/ (the MCP tools, their instructions and the call pipeline) → operations/
(what each tool does, and its speakable reply in operations/speech.py) → fleet/ (which
agent host an id names) → bridge/ (agent-bridge client and its typed answers);
state/registry.py keeps the hosts in bridges.json, cli/ changes it, enrollment/ lets
bridges add themselves to it, and lan/ serves that to bridges on the LAN and lets a LAN
service register for events/, which tells it about tool calls (through mcp/'s CallEvents
middleware). identity/ signs the connector in and keeps its tokens. edge/ stands in front
of it all: it lets only the LAN reach lan/ and only loopback (the tunnel) the rest, checks
the tokens, Host and Origin and guards the MCP endpoint.
infra/ holds what they all build on: state files, the state folder's lock, secret
hashing, LAN address rules, settings, logging, invalid input in words. This module locks
the state folder, builds them from the settings, stacks them and starts and stops them;
server.py is uvicorn's entry point.
"""

import asyncio
import logging
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from mcp.server.mcpserver import MCPServer
from starlette.types import ASGIApp, Receive, Scope, Send

from mcp_gateway.bridge import AgentBridge, BridgeError
from mcp_gateway.edge import MCP_PATH, TRANSPORT_SECURITY, McpFront, ZoneGate
from mcp_gateway.enrollment.self_service import SelfService
from mcp_gateway.enrollment.window import Enrollment
from mcp_gateway.events import Deliverer, WebhookState
from mcp_gateway.fleet import Fleet
from mcp_gateway.identity import GatewayOAuth
from mcp_gateway.infra.settings import Settings, StartupError
from mcp_gateway.infra.state_lock import StateDirLock
from mcp_gateway.lan.enrollment import enrollment_routes
from mcp_gateway.lan.router import LanRouter
from mcp_gateway.lan.webhook import webhook_routes
from mcp_gateway.mcp import build_server, name_hosts
from mcp_gateway.state.registry import Registry, RegistryError

log = logging.getLogger(__name__)

Lifespan = Callable[[], AbstractAsyncContextManager[None]]


def create_app(
    settings: Settings,
    connect: Callable[[str, str], AgentBridge] = AgentBridge.connect,
    oauth: GatewayOAuth | None = None,
    enrollment: Enrollment | None = None,
    check_hosts: bool = True,
    make_deliverer: Callable[[WebhookState], Deliverer] = Deliverer,
) -> ASGIApp:
    """`connect` makes the client for a bridge's URL and token, `make_deliverer` the
    webhook's for webhook.json; `check_hosts` asks every host about itself at startup."""
    lock = StateDirLock(settings.state_dir)
    # From here the state folder is locked: a start that fails unlocks it here, a started
    # app in its lifespan. The clients made before that have opened no connection, so
    # they hold nothing.
    try:
        return _build(
            settings, connect, lock, oauth, enrollment, check_hosts, make_deliverer
        )
    except BaseException as error:
        lock.release()
        if isinstance(error, RegistryError):
            raise StartupError(str(error)) from None
        raise


def _build(
    settings: Settings,
    connect: Callable[[str, str], AgentBridge],
    lock: StateDirLock,
    oauth: GatewayOAuth | None,
    enrollment: Enrollment | None,
    check_hosts: bool,
    make_deliverer: Callable[[WebhookState], Deliverer],
) -> ASGIApp:
    oauth = oauth or GatewayOAuth(settings)
    registry = Registry(settings.state_dir / "bridges.json")
    fleet = Fleet(registry, connect)
    webhook = WebhookState(settings.state_dir / "webhook.json")
    deliverer = make_deliverer(webhook)
    mcp = build_server(fleet, oauth, deliverer)
    # The instructions name the hosts, so they follow the registry.
    fleet.on_change = lambda names: name_hosts(mcp, names)
    fleet.on_change(registry.names())
    transport = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TRANSPORT_SECURITY,
    )
    started = _Started(transport, _lifespan(mcp, fleet, deliverer, lock, check_hosts))
    app = McpFront(
        _Refreshing(started, fleet.refresh),
        oauth.load_access_token,
        oauth.resource_metadata_url,
        settings.public_host,
    )
    # In front of the token check: bridges have no OAuth token, and the routes check their own.
    enrollment = enrollment or Enrollment(settings.state_dir / "enrollment.json")

    async def tool_names() -> set[str]:
        return {tool.name for tool in await mcp.list_tools()}

    lan = LanRouter(
        [
            *enrollment_routes(SelfService(registry, enrollment, connect)),
            *webhook_routes(webhook, deliverer, tool_names),
        ]
    )
    return ZoneGate(app, lan)


def _lifespan(
    mcp: MCPServer,
    fleet: Fleet,
    deliverer: Deliverer,
    lock: StateDirLock,
    check_hosts: bool,
) -> Lifespan:
    """Startup and shutdown, around the MCP session manager's run:

    - at startup the agent hosts are brought up to date with bridges.json, which
      `mcp-gateway bridges` may have changed;
    - at startup every host is asked about itself in the background, so an upgrade on
      either side shows in bridges.json without waiting for a tool call;
    - on shutdown, or a startup or shutdown that failed, the agent-bridge and webhook
      clients are closed and the state folder unlocked.
    """

    @asynccontextmanager
    async def lifespan() -> AsyncIterator[None]:
        checking: asyncio.Task | None = None
        try:
            await fleet.refresh()
            if check_hosts:
                # Not awaited: a sleeping host would hold up /mcp.
                checking = asyncio.create_task(_check_hosts(fleet))
            async with mcp.session_manager.run():
                yield
        finally:
            if checking is not None:
                checking.cancel()
                await asyncio.gather(checking, return_exceptions=True)
            await fleet.aclose()
            await deliverer.aclose()
            lock.release()

    return lifespan


class _Started:
    """`app`, with its ASGI lifespan events answered by `lifespan` in place of its own."""

    def __init__(self, app: ASGIApp, lifespan: Lifespan):
        self.app = app
        self.lifespan = lifespan

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "lifespan":
            await self.app(scope, receive, send)
            return
        # As Starlette's Router answers them.
        started = False
        await receive()  # lifespan.startup
        try:
            async with self.lifespan():
                await send({"type": "lifespan.startup.complete"})
                started = True
                await receive()  # lifespan.shutdown
        except BaseException:
            stage = "shutdown" if started else "startup"
            await send(
                {"type": f"lifespan.{stage}.failed", "message": traceback.format_exc()}
            )
            raise
        await send({"type": "lifespan.shutdown.complete"})


class _Refreshing:
    """`app`, bringing the agent hosts up to date with bridges.json before every MCP request
    (McpFront let through): `mcp-gateway bridges` may have changed it."""

    def __init__(self, app: ASGIApp, refresh: Callable[[], Awaitable[None]]):
        self.app = app
        self.refresh = refresh

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == MCP_PATH:
            await self.refresh()
        await self.app(scope, receive, send)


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
