"""What claude.ai sees of the gateway: its instructions and its tools (names, schemas,
descriptions, annotations). Compared with tests/snapshots/surface.json, so a change to it is
always a deliberate one.

To accept a change: MCP_GATEWAY_UPDATE_SNAPSHOT=1, run this test, commit the file.
"""

import inspect
import json
import os
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from mcp_gateway.bridge import AgentBridge
from mcp_gateway.infra.settings import Settings
from mcp_gateway.server import create_app
from mcp_gateway.state.registry import Registry
from oauth_seed import seed_access_token

# Read at import: the autouse fixture in conftest.py removes MCP_GATEWAY_* before each test.
UPDATE = os.environ.get("MCP_GATEWAY_UPDATE_SNAPSHOT") == "1"
SNAPSHOT = Path(__file__).parent / "snapshots" / "surface.json"

TOKEN = "g" * 32
HOST = "mcp.example.com"
BRIDGE_URL = "http://agents.lan:8765"
INFO = {
    "api_version": 2,
    "bridge_id": None,
    "name": "mac",
    "platform": "darwin",
    "bridge_version": "0.1.0",
    "herdr_version": "0.9.5",
    "roots": ["/Users/me/projects"],
    "projects_root": "/Users/me/projects",
    "accounts": [],
    "max_agents": 10,
}
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "Host": HOST,
}
INITIALIZE = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "t", "version": "1"},
}


@pytest.fixture
def surface(tmp_path: Path) -> dict:
    Registry(tmp_path / "bridges.json").add("mac", BRIDGE_URL, "b" * 32, INFO)
    seed_access_token(tmp_path, TOKEN)
    bridge = AgentBridge(
        httpx.AsyncClient(
            base_url=BRIDGE_URL,
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=INFO)),
        )
    )
    settings = Settings(
        oauth_passphrase="p" * 24,
        state_dir=tmp_path,
        public_host=HOST,
    )
    app = create_app(settings, lambda url, token: bridge, check_hosts=False)
    with TestClient(
        app, base_url=f"https://{HOST}", client=("127.0.0.1", 50000)
    ) as client:

        def rpc(method: str, params: dict) -> dict:
            response = client.post(
                "/mcp",
                headers=HEADERS,
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            )
            assert response.status_code == 200, response.text
            return response.json()["result"]

        tools = rpc("tools/list", {})["tools"]
        # Python 3.13 strips docstrings' indentation and 3.11 keeps it; the words are what count.
        for tool in tools:
            tool["description"] = inspect.cleandoc(tool["description"])
        return {
            "instructions": rpc("initialize", INITIALIZE)["instructions"],
            "tools": tools,
        }


def test_what_claude_ai_sees_is_unchanged(surface: dict) -> None:
    if UPDATE:
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(json.dumps(surface, indent=2, sort_keys=True) + "\n")
    expected = json.loads(SNAPSHOT.read_text())
    assert surface == expected, (
        "The tools or instructions claude.ai sees changed. If that is intended, rerun with "
        "MCP_GATEWAY_UPDATE_SNAPSHOT=1 and commit tests/snapshots/surface.json."
    )
