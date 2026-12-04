"""The MCP server: the tools of each group, the sign-in page, /healthz, and plain-sentence
errors."""

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import TextContent
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from mcp_gateway.fleet import Fleet, Refusal
from mcp_gateway.oauth import LOGIN_PATH, GatewayOAuth
from mcp_gateway.operations import (
    AgentDetails,
    AnswerAgent,
    EmergencyBroadcast,
    ListAgents,
    ReadOutput,
    RenameAgent,
    SendPrompt,
    StartAgent,
    StopAgent,
    WaitForAgent,
)
from mcp_gateway.replies import invalid
from mcp_gateway.tools.adapter import add_operation
from mcp_gateway.tools.instructions import INSTRUCTIONS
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
    # tools/list gives the tools in the order they're registered.
    for operation in (
        ListAgents(fleet),
        AgentDetails(fleet),
        ReadOutput(fleet),
        SendPrompt(fleet),
        EmergencyBroadcast(fleet),
        WaitForAgent(fleet),
        AnswerAgent(fleet),
        StartAgent(fleet),
        RenameAgent(fleet),
        StopAgent(fleet),
    ):
        add_operation(mcp, operation)

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    return mcp


class _Server(MCPServer):
    """Reports invalid tool arguments in one plain sentence; pydantic's own report is
    several lines with the pattern, the input and a URL, and it would be read aloud.

    Reports a Refusal as the tool error it is; the SDK takes anything but a ToolError for
    a crash and hides its text.

    Tells the webhook, if one is registered for the tool, about each call's start and end,
    with the reply or error exactly as the caller gets it."""

    def __init__(self, *args, deliverer: Deliverer | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.deliverer = deliverer

    async def call_tool(self, name, arguments, context=None):
        call_id = self.deliverer.request(name, arguments) if self.deliverer else None
        try:
            result = await self._call_tool(name, arguments, context)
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

    async def _call_tool(self, name, arguments, context):
        try:
            return await super().call_tool(name, arguments, context)
        except UnexpectedToolError as error:
            refusal = error.__cause__
            if not isinstance(refusal, Refusal):
                raise
            # As the SDK words a ToolError the tool raised.
            raise ToolError(f"Error executing tool {name}: {refusal}") from refusal
        except ToolError as error:
            cause = error.__cause__
            if isinstance(error, UnexpectedToolError) or not isinstance(
                cause, ValidationError
            ):
                raise
            # Chained to the ValidationError so the SDK still logs the rejected fields.
            raise ToolError(
                f"Error executing tool {name}: {invalid(cause.errors())}"
            ) from cause


def _text(result) -> str:
    """The text of a tool result's first TextContent, else ""."""
    for content in getattr(result, "content", None) or []:
        if isinstance(content, TextContent):
            return content.text
    return ""
