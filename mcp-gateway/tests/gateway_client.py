"""The whole gateway over fake agent-bridges, called as claude.ai calls it: HTTP through
the local cloudflared, a signed-in OAuth token, JSON-RPC tools/call. For tests of that
stack; an operation's own replies are tested on a Fleet (test_operations.py)."""

from pathlib import Path
from typing import Any

import httpx
from starlette.testclient import TestClient

from fake_bridge import Hosts
from mcp_gateway.app import create_app
from mcp_gateway.infra.settings import Settings
from oauth_seed import seed_access_token

# An OAuth access token, seeded by gateway().
MCP_TOKEN = "g" * 32
HOST = "mcp.example.com"
# Requests come through the local cloudflared; only it reaches /mcp.
CLOUDFLARED = ("127.0.0.1", 50000)
SETTINGS = Settings(
    oauth_passphrase="p" * 24,
    # Replaced with the hosts' state folder by gateway(): the gateway locks it at startup.
    state_dir=Path("/nonexistent/mcp-gateway-state"),
    public_host=HOST,
)
MCP_HEADERS = {
    "Authorization": f"Bearer {MCP_TOKEN}",
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "Host": HOST,
}


def gateway(hosts: Hosts, check_hosts: bool = False, **settings: Any) -> TestClient:
    """A client of the gateway app over `hosts`, its state in the folder of their
    registry, with MCP_TOKEN signed in. Enter it (`with`) to start the app. Asking every
    host at startup is off unless a test is about it: its /info requests would come at
    any time."""
    state_dir = hosts.registry.path.parent
    seed_access_token(state_dir, MCP_TOKEN)
    app = create_app(
        SETTINGS.model_copy(update={"state_dir": state_dir, **settings}),
        hosts.connect,
        check_hosts=check_hosts,
    )
    return TestClient(app, base_url=f"https://{HOST}", client=CLOUDFLARED)


def rpc(
    client: TestClient,
    method: str,
    params: dict | None = None,
    headers: dict[str, str] = MCP_HEADERS,
) -> httpx.Response:
    return client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
    )


def call_tool(client: TestClient, tool: str, /, **arguments: Any) -> tuple[bool, str]:
    """Whether the call failed, and its reply text. Positional-only, so a tool's own
    `name` or `tool` argument passes as a keyword."""
    response = rpc(client, "tools/call", {"name": tool, "arguments": arguments})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    return result.get("isError", False), result["content"][0]["text"]


def tools(client: TestClient) -> dict[str, dict]:
    """tools/list's tools by name."""
    listed = rpc(client, "tools/list").json()["result"]["tools"]
    return {tool["name"]: tool for tool in listed}
