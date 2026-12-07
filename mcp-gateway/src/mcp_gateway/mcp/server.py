"""The MCP server: the gateway's tools, the sign-in page and /healthz; each tool call runs
through the call pipeline."""

from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from mcp_gateway.events import Deliverer
from mcp_gateway.fleet import Fleet
from mcp_gateway.identity import LOGIN_PATH, GatewayOAuth
from mcp_gateway.mcp.instructions import INSTRUCTIONS, instructions
from mcp_gateway.mcp.pipeline import (
    ArgumentWording,
    Call,
    CallEvents,
    Middleware,
    run,
)
from mcp_gateway.mcp.tools import add_tools


def build_server(
    fleet: Fleet,
    oauth: GatewayOAuth,
    deliverer: Deliverer | None = None,
) -> MCPServer:
    pipeline: list[Middleware] = [ArgumentWording()]
    if deliverer is not None:
        # Outermost, so the webhook's events carry each error as worded by the rest.
        pipeline = [CallEvents(deliverer), *pipeline]
    # With these the SDK serves the OAuth metadata, /register, /authorize, /token and
    # /revoke, and checks the token on /mcp.
    mcp = _Server(
        name="claude-remote",
        instructions=INSTRUCTIONS,
        auth=oauth.auth_settings(),
        auth_server_provider=oauth,
        pipeline=pipeline,
    )
    mcp.custom_route(LOGIN_PATH, methods=["GET", "POST"])(oauth.sign_in.login)
    add_tools(mcp, fleet)

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    return mcp


def name_hosts(mcp: MCPServer, names: list[str]) -> None:
    """Puts the agent hosts `names` in the instructions claude.ai gets at initialize."""
    # The SDK reads them there and has no setter for them.
    mcp._lowlevel_server.instructions = instructions(names)  # noqa: SLF001 - the SDK has no setter


class _Server(MCPServer):
    """Runs each tool call through its pipeline, then the SDK's own call."""

    def __init__(self, *args, pipeline: list[Middleware], **kwargs):
        super().__init__(*args, **kwargs)
        # Outermost first. (Not `middleware`: the SDK's own, around every message, has that
        # name.)
        self.pipeline = pipeline

    async def call_tool(self, name, arguments, context=None):
        return await run(self.pipeline, Call(name, arguments, context), self._sdk_call)

    async def _sdk_call(self, call: Call):
        return await super().call_tool(call.name, call.arguments, call.context)
