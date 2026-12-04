"""The MCP server: the gateway's tools, the sign-in page and /healthz; each tool call runs
through the call pipeline."""

from mcp.server.mcpserver import MCPServer
from mcp.types import TextContent
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from mcp_gateway.fleet import Fleet
from mcp_gateway.mcp.instructions import INSTRUCTIONS
from mcp_gateway.mcp.pipeline import ArgumentWording, Call, Middleware, run
from mcp_gateway.mcp.tools import add_tools
from mcp_gateway.oauth import LOGIN_PATH, GatewayOAuth
from mcp_gateway.webhook import Deliverer


def build_server(
    fleet: Fleet,
    oauth: GatewayOAuth,
    deliverer: Deliverer | None = None,
) -> MCPServer:
    # With these the SDK serves the OAuth metadata, /register, /authorize, /token and
    # /revoke, and checks the token on /mcp.
    mcp = _Server(
        name="claude-remote",
        instructions=INSTRUCTIONS,
        auth=oauth.auth_settings(),
        auth_server_provider=oauth,
        deliverer=deliverer,
    )
    mcp.custom_route(LOGIN_PATH, methods=["GET", "POST"])(oauth.login)
    add_tools(mcp, fleet)

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    return mcp


class _Server(MCPServer):
    """Runs each tool call through its pipeline, then the SDK's own call.

    Tells the webhook, if one is registered for the tool, about each call's start and end,
    with the reply or error exactly as the caller gets it."""

    def __init__(self, *args, deliverer: Deliverer | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.deliverer = deliverer
        # Outermost first. (Not `middleware`: the SDK's own, around every message, has that
        # name.) The webhook's start and end (call_tool below) wrap them all, so it sees
        # each error as worded here.
        self.pipeline: list[Middleware] = [ArgumentWording()]

    async def call_tool(self, name, arguments, context=None):
        call_id = self.deliverer.request(name, arguments) if self.deliverer else None
        try:
            result = await run(
                self.pipeline, Call(name, arguments, context), self._sdk_call
            )
        except Exception as error:
            # The SDK answers with str(error) (a CancelledError is not an Exception: no event).
            if call_id:
                self.deliverer.response(call_id, name, False, str(error))
            raise
        if call_id:
            self.deliverer.response(
                call_id, name, not getattr(result, "is_error", False), _text(result)
            )
        return result

    async def _sdk_call(self, call: Call):
        return await super().call_tool(call.name, call.arguments, call.context)


def _text(result) -> str:
    """The text of a tool result's first TextContent, else ""."""
    for content in getattr(result, "content", None) or []:
        if isinstance(content, TextContent):
            return content.text
    return ""
