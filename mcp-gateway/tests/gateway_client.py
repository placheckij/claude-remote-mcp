"""The whole gateway over fake agent-bridges, called as claude.ai calls it: HTTP through
the local cloudflared, a signed-in OAuth token, JSON-RPC tools/call. For tests of that
stack; an operation's own replies are tested on a Fleet (test_operations.py)."""

from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from fake_bridge import Hosts
from mcp_gateway.app import create_app
from mcp_gateway.infra.settings import Settings
from oauth_seed import seed_access_token

HOST = "mcp.example.com"
# Requests come through the local cloudflared; only it reaches /mcp.
CLOUDFLARED = ("127.0.0.1", 50000)
SETTINGS = Settings(
    oauth_passphrase="p" * 24,
    # Replaced with the hosts' state folder by gateway(): the gateway locks it at startup.
    state_dir=Path("/nonexistent/mcp-gateway-state"),
    public_host=HOST,
)
# Every /mcp request's headers but Authorization, which carries the client's token.
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "Host": HOST,
}


class GatewayClient(TestClient):
    """A client of the gateway app through the local cloudflared, with `token` an access
    token signed in to it."""

    def __init__(self, app: Any, token: str):
        super().__init__(app, base_url=f"https://{HOST}", client=CLOUDFLARED)
        self.token = token

    def mcp_headers(self, authorization: str | None = None) -> dict[str, str]:
        """MCP_HEADERS with `authorization`, by default "Bearer <token>"."""
        if authorization is None:
            authorization = f"Bearer {self.token}"
        return {**MCP_HEADERS, "Authorization": authorization}


def gateway(hosts: Hosts, check_hosts: bool = False, **settings: Any) -> GatewayClient:
    """A client of the gateway app over `hosts`, its state in the folder of their
    registry, with a token signed in. Enter it (`with`) to start the app. Asking every
    host at startup is off unless a test is about it: its /info requests would come at
    any time."""
    state_dir = hosts.registry.path.parent
    token = seed_access_token(state_dir)
    app = create_app(
        SETTINGS.model_copy(update={"state_dir": state_dir, **settings}),
        hosts.connect,
        check_hosts=check_hosts,
    )
    return GatewayClient(app, token)


def rpc(
    client: GatewayClient,
    method: str,
    params: dict | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    """`headers` by default the client's signed-in mcp_headers()."""
    return client.post(
        "/mcp",
        headers=client.mcp_headers() if headers is None else headers,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
    )


def call_tool(
    client: GatewayClient, tool: str, /, **arguments: Any
) -> tuple[bool, str]:
    """Whether the call failed, and its reply text. Positional-only, so a tool's own
    `name` or `tool` argument passes as a keyword."""
    response = rpc(client, "tools/call", {"name": tool, "arguments": arguments})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    return result.get("isError", False), result["content"][0]["text"]


def tools(client: GatewayClient) -> dict[str, dict]:
    """tools/list's tools by name."""
    listed = rpc(client, "tools/list").json()["result"]["tools"]
    return {tool["name"]: tool for tool in listed}
