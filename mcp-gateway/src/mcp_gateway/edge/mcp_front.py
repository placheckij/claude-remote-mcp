"""Everything in front of the MCP transport at /mcp: the token check, with redacted logging
of rejections, the Host and Origin checks, and the 405 for GET."""

import hashlib
import logging
from collections.abc import Awaitable, Callable

from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from mcp_gateway.infra.secrets import bearer_token

log = logging.getLogger(__name__)

MCP_PATH = "/mcp"
# claude.ai calls the connector from Anthropic's servers and may send no Origin at all
# (accepted); Anthropic also serves Claude from claude.com.
ALLOWED_ORIGINS = ("https://claude.ai", "https://claude.com")
# Hosts taken with a port (any port, but not none), besides the public one: checks from the
# gateway's host itself.
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
# The transport's own Host and Origin checks (DNS-rebinding protection) are off: McpFront
# makes them, once, and logs what it refuses. The transport still checks the Content-Type.
TRANSPORT_SECURITY = TransportSecuritySettings(enable_dns_rebinding_protection=False)

# Headers whose values are logged as they are; any other value is replaced by its length,
# so a credential in an unexpected header never reaches the log.
SAFE_HEADERS = frozenset(
    {
        "host",
        "user-agent",
        "accept",
        "accept-encoding",
        "accept-language",
        "content-type",
        "content-length",
        "origin",
        "referer",
        "connection",
        "cf-ray",
        "cf-visitor",
        "cf-ipcountry",
        "cf-connecting-ip",
        "x-forwarded-for",
        "x-forwarded-proto",
        "mcp-protocol-version",
        "mcp-session-id",
    }
)
# Schemes short and well known enough to show; anything else may be the token itself.
KNOWN_SCHEMES = frozenset({"bearer", "basic", "digest", "token"})


class McpFront:
    """What the MCP endpoint needs before the transport; every other path passes (the OAuth
    endpoints, the sign-in page and the health check check what they need). In order:

    - a request without a valid token (an OAuth access token) is refused, and logged with
      its headers, secrets redacted. The SDK checks the token again behind this;
    - a Host other than `public_host` or a loopback host with a port is refused (a
      loopback host without one too): the request may come through DNS rebinding;
    - a refused Origin is logged as an error: the request had a valid token, so it most
      likely came from the Claude app, and every call will fail the same way;
    - GET answers 405, as the spec allows: stateless mode never sends anything on a GET
      stream, which would only hold a task open until the client hangs up.
    """

    def __init__(
        self,
        app: ASGIApp,
        verify: Callable[[str], Awaitable[object | None]],
        resource_metadata_url: str,
        public_host: str,
    ):
        self.app = app
        self.verify = verify
        self.challenge = f'Bearer resource_metadata="{resource_metadata_url}"'
        self.public_host = public_host

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] != MCP_PATH:
            await self.app(scope, receive, send)
            return
        method, path = scope["method"], scope["path"]
        headers = Headers(scope=scope)
        if reason := await self._rejection(headers.get("authorization")):
            log.warning(
                "401 %s %s: %s; headers: %s",
                method,
                path,
                reason,
                _describe_headers(scope["headers"]),
            )
            response = JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": self.challenge},
            )
        elif not self._host_allowed(host := headers.get("host", "")):
            log.warning("421 %s %s: Host %r is not this gateway's", method, path, host)
            response = JSONResponse({"error": "host not allowed"}, status_code=421)
        elif (origin := headers.get("origin")) and origin not in ALLOWED_ORIGINS:
            log.error(
                "403 %s %s: Origin %r is not allowed (allowed: %s); the token was valid, "
                "so if this is the Claude app, every call fails until the Origin is allowed",
                method,
                path,
                origin,
                ", ".join(ALLOWED_ORIGINS),
            )
            response = JSONResponse({"error": "origin not allowed"}, status_code=403)
        elif method == "GET":
            response = JSONResponse(
                {"error": "method not allowed"},
                status_code=405,
                headers={"Allow": "POST"},
            )
        else:
            await self.app(scope, receive, send)
            return
        await response(scope, receive, send)

    async def _rejection(self, header: str | None) -> str | None:
        """Why the Authorization header is refused, or None if it is accepted."""
        if header is None:
            return "no authorization header"
        # The token itself must match exactly.
        provided = bearer_token(header)
        if provided is None:
            return "scheme is not Bearer"
        if not provided or await self.verify(provided) is None:
            return "unknown or expired token"
        return None

    def _host_allowed(self, host: str) -> bool:
        if host == self.public_host:
            return True
        name, colon, port = host.rpartition(":")
        return bool(colon and port) and name in LOOPBACK_HOSTS


def _describe_token(token: bytes) -> str:
    """Length and a short hash: enough to tell two tokens apart, useless to an attacker."""
    return f"<{len(token)} chars, sha256 {hashlib.sha256(token).hexdigest()[:8]}>"


def _describe_headers(headers: list[tuple[bytes, bytes]]) -> str:
    parts = []
    for raw_name, raw_value in headers:
        name = raw_name.decode("latin-1").lower()
        value = raw_value.decode("latin-1")
        if name in ("authorization", "proxy-authorization"):
            scheme, separator, token = value.partition(" ")
            if separator and scheme.lower() in KNOWN_SCHEMES:
                value = f"{scheme!r} + {_describe_token(token.encode('latin-1'))}"
            else:
                value = f"no known scheme, {_describe_token(raw_value)}"
        elif name not in SAFE_HEADERS:
            value = f"<redacted, {len(value)} chars>"
        parts.append(f"{name}={value}")
    return ", ".join(parts)
