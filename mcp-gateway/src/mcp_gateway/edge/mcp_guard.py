"""What the MCP endpoint needs before the transport, behind the token check."""

import logging
from collections.abc import Awaitable, Callable

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

log = logging.getLogger(__name__)

# claude.ai calls the connector from Anthropic's servers and may send no Origin at all
# (accepted); Anthropic also serves Claude from claude.com.
ALLOWED_ORIGINS = ("https://claude.ai", "https://claude.com")


class McpGuard:
    """The parts of the transport the SDK leaves to the server, behind the token check:

    - a refused Origin is logged as an error: the request had a valid token, so it most
      likely came from the Claude app, and every call will fail the same way;
    - GET /mcp answers 405, as the spec allows: stateless mode never sends anything on a GET
      stream, which would only hold a task open until the client hangs up;
    - before every MCP request `refresh` brings the agent hosts up to date with
      bridges.json, which `mcp-gateway bridges` may have changed.
    """

    def __init__(self, app: ASGIApp, refresh: Callable[[], Awaitable[None]]):
        self.app = app
        self.refresh = refresh

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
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
            await self.refresh()
        await self.app(scope, receive, send)
